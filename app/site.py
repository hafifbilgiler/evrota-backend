"""
evrota.app web sitesinin verisi: Türkiye şarj haritası, il sayfaları, şarj fiyatları.
Uçlar şifresizdir çünkü içindeki her şey herkese açık bilgidir: EPDK resmi istasyon listesi ve firmaların tarifeleri.
Google'dan gelen veri (doluluk, puan) burada verilmez. Hazır cevap bellekte durur, istek başına iş yapılmaz; tablo gecede bir yenilenir.
"""
import asyncio
import json
import logging
import re
import time
from collections import Counter, defaultdict
from statistics import median
from typing import Optional

from . import cache, db, epdk, iller, trip_cost

log = logging.getLogger("evrota.site")
TTL = 3600
FAST, ULTRA = 50, 150             # kW: hızlı ve çok hızlı şarj
_data: dict = {}
_at = 0.0
_lock = asyncio.Lock()


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", iller.norm(s)).strip("-")


def ilce_of(address: str, il: str) -> str:
    """ "… No:1 Buca / İZMİR" → Buca """
    head = re.split(r"/(?=[^/]*$)", address or "")[0].strip(" ,")
    w = head.split()
    if not w:
        return "Merkez"
    d = re.sub(r"[^\wçğıöşüÇĞİÖŞÜâ]", "", w[-1])
    if d == "Mayıs" and len(w) > 1:
        d = "19 Mayıs"
    return "Merkez" if not d or re.search(r"\d{3}", d) or iller.norm(d) in ("mah", "mahallesi", "cad", "caddesi", "sokagi", iller.norm(il)) \
        else d[:1] + d[1:]


def _dc(conn: list) -> int:
    return sum(c["count"] for c in conn if c["type"] not in ("Type 2", "Type 1"))


def _sum(sites: list) -> dict:
    return {"nokta": len(sites), "soket": sum(s["total"] for s in sites), "dc": sum(s["dc"] for s in sites),
            "hizli": sum(s["kw"] >= FAST for s in sites), "ultra": sum(s["kw"] >= ULTRA for s in sites),
            "yesil": sum(s["green"] for s in sites), "enGuc": max([s["kw"] for s in sites if s["kw"] <= 1000] or [0])}


def build(rows: list) -> dict:
    """rows: epdk_sites satırları. Dönüş: {"ozet", "noktalar", "il": {slug: …}}"""
    by = defaultdict(list)
    for r in rows:
        il = iller.from_address(r["address"]) or iller.at(r["lat"], r["lng"])
        if not il:
            continue
        conn = r["connectors"]
        conn = json.loads(conn) if isinstance(conn, str) else (conn or [])
        name = re.sub(r"\s+", " ", r["name"]).strip()
        by[il].append({"name": epdk.title_case(name) if name == name.upper() and len(name) > 5 else name,
                       "brand": r["brand"] or r["operator"], "ilce": ilce_of(r["address"], il), "lat": r["lat"], "lng": r["lng"],
                       "kw": r["max_kw"], "total": r["total"], "dc": _dc(conn), "green": bool(r["green"])})
    everyone = [s for v in by.values() for s in v]
    order = sorted(by, key=lambda x: -len(by[x]))
    ozet = {"toplam": {**_sum(everyone), "firma": len({s["brand"] for s in everyone})},
            "firmalar": Counter(s["brand"] for s in everyone).most_common(12),
            "iller": [{"ad": il, "slug": slug(il), "sira": i + 1, **_sum(by[il]),
                       "firmalar": Counter(s["brand"] for s in by[il]).most_common(4)} for i, il in enumerate(order)]}
    # Harita noktaları: il sırasına göre [enlem, boylam (x1000), tür]; tür 0 AC, 1 hızlı, 2 çok hızlı, +4 yeşil enerji
    kind = lambda s: (2 if s["kw"] >= ULTRA else 1 if s["kw"] >= FAST else 0) + (4 if s["green"] else 0)     # noqa: E731
    noktalar = {slug(il): [x for s in by[il] for x in (round(s["lat"] * 1000), round(s["lng"] * 1000), kind(s))] for il in order}
    pages = {}
    for i, il in enumerate(order):
        v = by[il]
        d = defaultdict(list)
        for s in v:
            d[s["ilce"]].append(s)
        best = sorted(v, key=lambda s: (-min(s["kw"], 1000), -s["dc"], s["name"]))
        pages[slug(il)] = {
            "ad": il, "slug": slug(il), "sira": i + 1, **_sum(v),
            "ilceler": sorted(({"ad": k, **_sum(x)} for k, x in d.items()), key=lambda x: -x["nokta"]),
            "firmalar": Counter(s["brand"] for s in v).most_common(10),
            "enHizli": [{"ad": s["name"], "firma": s["brand"], "ilce": s["ilce"], "kw": s["kw"], "soket": s["total"], "yesil": s["green"],
                         "yer": [round(s["lat"], 5), round(s["lng"], 5)]} for s in best[:24] if s["kw"] >= 22],
            "merkez": [[k, round(median(s["lat"] for s in x), 4), round(median(s["lng"] for s in x), 4)]
                       for k, x in sorted(d.items(), key=lambda q: -len(q[1]))[:22]],
            "noktalar": [[round(s["lat"], 4), round(s["lng"], 4), s["kw"], s["brand"], s["name"][:60]] for s in v]}
    return {"ozet": ozet, "noktalar": noktalar, "il": pages}


async def _load() -> Optional[dict]:
    global _data, _at
    if _data and time.time() - _at < TTL:
        return _data
    async with _lock:
        if _data and time.time() - _at < TTL:
            return _data
        if db._pool is None:
            return _data or None
        try:
            async with db._pool.acquire() as c:
                rows = [dict(r) for r in await c.fetch("SELECT * FROM epdk_sites")]
                seen = await c.fetchval("SELECT max(seen_at) FROM epdk_sites")
            if len(rows) < 3000:                    # katalog daha dolmamış
                return _data or None
            new = await asyncio.to_thread(build, rows)
            new["ozet"]["tarih"] = seen.astimezone(trip_cost.TR).date().isoformat()
            for p in new["il"].values():
                p["tarih"] = new["ozet"]["tarih"]
            _data, _at = new, time.time()
        except Exception as e:
            log.warning("Site verisi hazırlanamadı: %s", e)
            _at = time.time() - TTL + 120           # iki dakika sonra yeniden
    return _data or None


async def ozet() -> Optional[dict]:
    d = await _load()
    return d and d["ozet"]


async def noktalar() -> Optional[dict]:
    d = await _load()
    return d and d["noktalar"]


async def il(s: str) -> Optional[dict]:
    d = await _load()
    return d and d["il"].get(s)


async def fiyatlar() -> dict:
    """Firmaların AC ve DC tarifesi ile akaryakıt; hangi gün doğrulandığıyla."""
    p = await trip_cost.merged_prices()
    ch = p.get("charging") or {}
    return {"guncel": p.get("updated"), "dcOrt": ch.get("dcAvgTlKwh"), "acOrt": ch.get("acAvgTlKwh"),
            "firmalar": [{"ad": o["name"], "ac": o.get("acTlKwh"), "dc": o.get("dcTlKwh"), "not": o.get("not") or "",
                          "tarih": o.get("tarih") or p.get("updated")} for o in ch.get("operators") or [] if o.get("name")],
            "benzin": (p.get("fuel") or {}).get("benzinTlL"), "motorin": (p.get("fuel") or {}).get("motorinTlL"),
            "ev": (p.get("electricity") or {}).get("homeTlKwh")}
