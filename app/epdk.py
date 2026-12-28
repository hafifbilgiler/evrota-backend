"""
EPDK şarj istasyonu kataloğu (Şarj@TR verisi, resmi ve ücretsiz).
  - Her gece apigateway.epdk.gov.tr/sarjIstasyonlari'dan tüm Türkiye çekilir (şifresiz, ~17.000 kayıt).
  - Aynı işletmecinin aynı noktadaki üniteleri tek "saha"da birleşir (soketler toplanır).
  - Sunum: Google kataloğuyla konumdan eşleşir. Eşleşen Google istasyonuna yeşil enerji, soket ve kW bilgisi eklenir;
    eşleşmeyen EPDK sahaları "epdk-..." kimliğiyle ayrı istasyon olarak gelir (anlık doluluk yok).
EPDK verisinde fiyat ve doluluk yoktur; fiyat işletmeci tarifesinden, doluluk Google'dan (yakın istasyonlar) gelir.
"""
import asyncio
import json
import logging
import math
import re
import time
from collections import Counter
from typing import Optional

import httpx

from . import cache, config, db, places

log = logging.getLogger("evrota.epdk")

URL = "https://apigateway.epdk.gov.tr/sarjIstasyonlari"
MATCH_M = 90           # Google istasyonu ile aynı yer sayılan en fazla mesafe
CLUSTER_M = 50         # aynı işletmecinin bu mesafedeki üniteleri tek saha

_SOCKET = {"AC_TYPE2": "Type 2", "DC_CCS": "CCS2", "DC_CHADEMO": "CHAdeMO", "AC_TYPE1": "Type 1", "DC_GBT": "GB/T"}

# EPDK'daki şirket unvanından fiyat tablosundaki firma adı (küçük harf, Türkçe kurallarla)
_TITLE_OPS = [
    ("ZES", r"\bzes\b|zorlu|electr[iı]p"), ("Eşarj", r"e-?[şs]arj|enerjisa"), ("Trugo", r"trugo|togg"),
    ("Voltrun", r"voltrun"), ("Sharz", r"sharz"), ("Tesla", r"tesla"), ("Shell Recharge", r"shell"),
    ("Opet", r"\bopet\b"), ("Petrol Ofisi", r"petrol ofisi"), ("D-Charge", r"d-?charge|do[ğg]u[şs] [şs]arj"), ("TÜVTÜRK", r"t[üu]vt[üu]rk"), ("Aksa", r"\baksa\b"), ("Astor", r"astor"),
    ("Beefull", r"beefull"), ("WAT Mobilite", r"\bwat\b"), ("G-charge", r"g-?charge|gersan"),
    ("Otopriz", r"otopriz"), ("Enyakıt", r"en ?yak[ıi]t"), ("Kalyon", r"kalyon|oncharge"),
    ("Mypower", r"my ?power"), ("EVBox", r"evbox"), ("Ionity", r"ionity"),
]
_TITLE_RE = [(n, re.compile(rx)) for n, rx in _TITLE_OPS]

_count_cache = {"n": 0, "t": 0.0}
DONE = "epdk:done:marka"  # içe aktarma kuralı değişince adı değişir, katalog açılışta yeniden okunur


def tr_lower(s: str) -> str:
    return (s or "").replace("I", "ı").replace("İ", "i").lower()


def operator_for(title: str, name: str, brand: str = "") -> str:
    """Firma adı: şirket unvanı, sonra EPDK'daki marka (ZES'in unvanı "Electrip", Otopriz'inki başka bir şirket), sonra istasyon adı."""
    for t in (tr_lower(title), tr_lower(brand)):
        for n, rx in _TITLE_RE:
            if rx.search(t):
                return n
    return places.operator_of(name)


_LEGAL = re.compile(r"\b(san(ayi)?|tic(aret)?|ltd|limited|şti|şirketi|a\.?ş|anonim|tm|yatırım(ları)?|sistemleri|hizmetleri|teknolojileri|pazarlama)\b.*$")


_EN = re.compile(r"[wqx]|charg|vehic|scien|energ|electr|magic|line$|minus|multi|mithra|epsis|gio|quik|meis|fortis|solarg", re.I)


def title_case(s: str) -> str:
    """BÜYÜK yazılmış adı okunur hale getirir: "KADIKÖY ÇARŞI AVM" → "Kadıköy Çarşı Avm"; İngilizce kelimede I, ı olmaz."""
    out = []
    for w in s.split():
        low = w.lower() if _EN.search(w) else tr_lower(w)
        m = re.search(r"\w", low)
        i = m.start() if m else 0
        out.append(low[:i] + ({"i": "İ", "ı": "I"}.get(low[i:i + 1], low[i:i + 1].upper()) if not _EN.search(w) else low[i:i + 1].upper()) + low[i + 1:])
    return " ".join(out)


def brand_label(operator: str, brand: str, title: str) -> str:
    """Sitede gösterilen firma adı. Bilinen firmaysa o; değilse EPDK'daki marka, hepsi büyük ya da küçük harfse düzeltilmiş."""
    if operator != "Diğer":
        return {"Kalyon": "Oncharge", "Enyakıt": "En Yakıt", "Aksa": "Aksa Şarj"}.get(operator, operator)
    b = re.sub(r"\s+", " ", brand or "").strip()
    if not b or len(b) > 28:
        b = _LEGAL.sub("", tr_lower(re.sub(r"\s+", " ", b or title))).strip(" ,.-")
        b = " ".join(b.split()[:3])
    if b == b.lower() or (b == b.upper() and len(b) > 4):
        b = title_case(b)
    b = re.sub(r"\s+(ve|ŞARJ İSTASYONLARI|Şarj İstasyonları)$", "", b).strip(" ,.-")
    return b or "Diğer"


def _kw(v) -> float:
    try:
        return float(str(v).replace(",", "."))
    except Exception:
        return 0.0


def _dist(lat1, lng1, lat2, lng2) -> float:
    """Kısa mesafeler için hızlı yaklaşık (m)."""
    x = math.radians(lng2 - lng1) * math.cos(math.radians((lat1 + lat2) / 2))
    y = math.radians(lat2 - lat1)
    return 6371000.0 * math.hypot(x, y)


def _site_id(no: str) -> str:
    digits = re.sub(r"\D", "", no or "")
    return "epdk-" + (digits or str(abs(hash(no)) % 10_000_000))


def build_sites(rows: list) -> list:
    """EPDK kayıtlarını sahalara toplar (aynı unvan, 50 m içinde)."""
    cells = {}
    sites = []
    for r in rows:
        try:
            lat, lng = float(r.get("enlem")), float(r.get("boylam"))
        except Exception:
            continue
        if not (35.5 <= lat <= 42.5 and 25.5 <= lng <= 45.0):
            continue
        if "HALKA" not in (r.get("hizmetSekli") or "HALKA"):
            continue        # özel kullanım (site, filo) istasyonları gösterilmez
        title = (r.get("sarjAgiIsletmecisiUnvan") or r.get("sarjIstasyonuIsletmecisi") or "").strip()
        ck = (round(lat / 0.0005), round(lng / 0.0006))
        site = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for s in cells.get((ck[0] + dx, ck[1] + dy), []):
                    if s["title"] == title and _dist(lat, lng, s["lat"], s["lng"]) <= CLUSTER_M:
                        site = s
                        break
                if site:
                    break
            if site:
                break
        if site is None:
            name = (r.get("sarjIstasyonuAdi") or "Şarj istasyonu").strip()
            site = {"id": _site_id(r.get("sarjIstasyonuNo")), "name": name, "title": title,
                    "operator": operator_for(title, name, r.get("marka") or ""),
                    "brand": (r.get("marka") or "").strip(), "address": (r.get("adres") or "").strip(),
                    "lat": lat, "lng": lng, "_conn": Counter(), "green": False, "units": 0}
            cells.setdefault(ck, []).append(site)
            sites.append(site)
        site["units"] += 1
        site["green"] = site["green"] or (r.get("yesilSarjIstasyonuMu") or "").upper() == "EVET"
        for so in r.get("soketler") or []:
            if not isinstance(so, dict):
                continue
            typ = _SOCKET.get(so.get("soketTuru") or "", "CCS2" if so.get("soketTipi") == "DC" else "Type 2")
            site["_conn"][(typ, int(round(_kw(so.get("soketGucu")))))] += 1
    out = []
    for s in sites:
        conn = [{"type": t, "kw": kw, "count": n, "available": None, "outOfService": None}
                for (t, kw), n in sorted(s.pop("_conn").items(), key=lambda x: -x[0][1])]
        s["brand"] = brand_label(s["operator"], s["brand"], s["title"])
        s["connectors"] = conn
        s["total"] = sum(c["count"] for c in conn)
        s["max_kw"] = max([c["kw"] for c in conn] or [0])
        out.append(s)
    return out


async def fetch_rows() -> Optional[list]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=10.0)) as client:
        r = await client.request("GET", URL, content=b"{}",
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    if r.status_code != 200:
        log.warning("EPDK HTTP %s: %s", r.status_code, r.text[:200])
        return None
    data = r.json().get("data")
    return data if isinstance(data, list) else None


async def import_now() -> int:
    """Tüm kataloğu çeker ve tabloyu yeniler. Dönüş: saha sayısı (0: yapılmadı)."""
    if not await db.ensure():
        return 0
    rows = await fetch_rows()
    if not rows or len(rows) < 5000:          # eksik/bozuk cevapla eldeki katalog silinmesin
        log.warning("EPDK verisi alınamadı ya da eksik (%s kayıt)", len(rows or []))
        return 0
    sites = build_sites(rows)
    started = time.time()
    vals = [(s["id"], s["name"][:200], s["operator"], s["title"][:300], s["address"][:300], s["lat"], s["lng"],
             json.dumps(s["connectors"], ensure_ascii=False), s["total"], s["max_kw"], s["green"], s["units"], s["brand"][:60])
            for s in sites]
    async with db._pool.acquire() as c:
        async with c.transaction():
            await c.executemany("""INSERT INTO epdk_sites (id, name, operator, title, address, lat, lng, connectors,
                                       total, max_kw, green, units, brand, seen_at)
                                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9,$10,$11,$12,$13, now())
                                   ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, operator=EXCLUDED.operator,
                                       title=EXCLUDED.title, address=EXCLUDED.address, lat=EXCLUDED.lat, lng=EXCLUDED.lng,
                                       connectors=EXCLUDED.connectors, total=EXCLUDED.total, max_kw=EXCLUDED.max_kw,
                                       green=EXCLUDED.green, units=EXCLUDED.units, brand=EXCLUDED.brand, seen_at=now()""", vals)
            await c.execute("DELETE FROM epdk_sites WHERE seen_at < now() - interval '2 days'")
    _count_cache.update(n=len(sites), t=time.time())
    other = Counter(s["title"] for s in sites if s["operator"] == "Diğer")
    log.info("EPDK kataloğu: %d kayıt, %d saha, %d yeşil, %.1f sn. Eşleşmeyen işletmeciler: %s",
             len(rows), len(sites), sum(1 for s in sites if s["green"]), time.time() - started,
             "; ".join(f"{t[:40]} ({n})" for t, n in other.most_common(8)))
    return len(sites)


async def ready() -> bool:
    """Katalog dolu mu (Google'ın uzak hücre taraması bu durumda atlanır). 10 dk önbellek."""
    if not config.EPDK_CATALOG or not db.ready():
        return False
    if time.time() - _count_cache["t"] > 600:
        try:
            async with db._pool.acquire() as c:
                _count_cache["n"] = int(await c.fetchval("SELECT count(*) FROM epdk_sites"))
        except Exception:
            _count_cache["n"] = 0
        _count_cache["t"] = time.time()
    return _count_cache["n"] >= 3000


async def sites_in_box(lat1: float, lat2: float, lng1: float, lng2: float, min_kw: int = 0) -> list:
    if not config.EPDK_CATALOG or db._pool is None:
        return []
    async with db._pool.acquire() as c:
        rows = await c.fetch("""SELECT * FROM epdk_sites WHERE lat BETWEEN $1 AND $2 AND lng BETWEEN $3 AND $4
                                  AND max_kw >= $5""", lat1, lat2, lng1, lng2, min_kw)
    return [as_station(r) for r in rows]


def as_station(r) -> dict:
    conn = r["connectors"]
    conn = json.loads(conn) if isinstance(conn, str) else (conn or [])
    lat, lng = r["lat"], r["lng"]
    return {"id": r["id"], "name": r["name"], "operator": r["operator"], "address": r["address"],
            "lat": lat, "lng": lng, "connectors": conn, "totalCount": r["total"], "availableCount": None,
            "maxKw": r["max_kw"], "updated": None, "rating": None, "ratingCount": 0,
            "mapsUri": f"https://www.google.com/maps/search/?api=1&query={lat},{lng}",
            "green": bool(r["green"]), "source": "epdk"}


def _ops_ok(a: str, b: str) -> bool:
    return a == b or a == "Diğer" or b == "Diğer"


def merge(google: list, sites: list) -> list:
    """Google istasyonlarına EPDK bilgisini ekler; eşleşmeyen EPDK sahalarını listeye katar."""
    cells = {}
    for g in google:
        cells.setdefault((round(g["lat"] / 0.001), round(g["lng"] / 0.0012)), []).append(g)
    extra = []
    for s in sites:
        ck = (round(s["lat"] / 0.001), round(s["lng"] / 0.0012))
        best, bd = None, MATCH_M + 1
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for g in cells.get((ck[0] + dx, ck[1] + dy), []):
                    if not _ops_ok(g.get("operator", "Diğer"), s["operator"]):
                        continue
                    d = _dist(s["lat"], s["lng"], g["lat"], g["lng"])
                    if d < bd:
                        best, bd = g, d
        if best is None:
            extra.append(s)
            continue
        best["green"] = bool(best.get("green")) or s["green"]
        if best.get("operator", "Diğer") == "Diğer" and s["operator"] != "Diğer":
            best["operator"] = s["operator"]
        if not best.get("connectors") or best.get("_epdkConn"):
            # Google'da soket bilgisi yok (ucuz kademe): EPDK'nınki kullanılır, aynı yerdeki sahalar toplanır
            merged = Counter()
            for c in (best.get("connectors") or []) + s["connectors"]:
                merged[(c["type"], c["kw"])] += c["count"]
            best["connectors"] = [{"type": t, "kw": kw, "count": n, "available": None, "outOfService": None}
                                  for (t, kw), n in sorted(merged.items(), key=lambda x: -x[0][1])]
            best["totalCount"] = sum(merged.values())
            best["maxKw"] = max([kw for (_, kw) in merged] or [0])
            best["_epdkConn"] = True
    out = google + extra
    for g in out:
        g.pop("_epdkConn", None)
    return out


async def loop() -> None:
    """Açılışta (katalog boşsa ya da 20 saatten eskiyse) ve sonra her gece bir kez içe aktarır."""
    await asyncio.sleep(45)
    while True:
        try:
            r = cache.client()
            if config.EPDK_CATALOG and r is not None and not await r.exists(DONE) \
                    and await r.set("epdk:lock", "1", nx=True, ex=1800):
                n = await import_now()
                await r.set(DONE, str(n), ex=(20 if n else 2) * 3600)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("EPDK içe aktarma hatası: %s", e)
        await asyncio.sleep(1800)
