"""
Bekleme (işgaliye) ücreti: şarj bitip araç çekilmeyince firmanın kestiği ücret.

Veri: data/bekleme_ucreti.json (firmanın kendi sayfasından, kaynak ve tarihiyle). Doğrulanmamış firma için rakam verilmez,
"ücret yok" da denmez; o durumda None döner ve uygulama "firmanın uygulamasından bak" yazar.

Tarifeler değişir: ayda bir Gemini + Google Search ile bakılır. İki ayrı site aynı yeni rakamı söylemeden ve ertesi günkü
ikinci sorguda da aynı çıkmadan değiştirilmez. Değişince Slack'e yazılır; arama ara kademeleri güvenle okuyamadığı için o firmada
yalnızca yeni ilk kademe gösterilir, dosya elle güncellenene kadar.

Sınama (ana sunucuda):  kubectl -n evrota exec deploy/evrota-api -- python -m app.bekleme ZES
"""
import asyncio
import json
import logging
import os
import sys
from datetime import datetime
from typing import Optional

from . import cache, config, slack, trip_cost

log = logging.getLogger("evrota.bekleme")
FILE = os.path.join(config.DATA_DIR, "bekleme_ucreti.json")
EVERY = 30 * 86400
_data: Optional[dict] = None
_over: dict = {}                 # {"ZES:dc": {"ucretsizDk", "ilk", "tarih"}}: aylık kontrolde değişen ilk kademeler


def _lower(s: str) -> str:
    return (s or "").replace("I", "ı").replace("İ", "i").lower()


def data() -> dict:
    global _data
    if _data is None:
        try:
            with open(FILE, encoding="utf-8") as f:
                _data = json.load(f)["firmalar"]
        except Exception as e:
            log.error("Bekleme ücreti dosyası okunamadı: %s", e)
            _data = {}
    return _data


def tl(v: float) -> str:
    """150 → "150 ₺", 1.5 → "1,50 ₺", 2800 → "2.800 ₺" """
    s = f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".") + " ₺"


def firm_of(operator: Optional[str], name: Optional[str] = None) -> Optional[str]:
    """Firma adı; işletmeci "Diğer" ise istasyon adından."""
    if operator in data():
        return operator
    if operator and operator != "Diğer":
        return None
    t = f" {_lower(name)} "
    return next((k for k, f in data().items() if any(f" {m} " in t for m in f["eslesme"])), None)


def _view(firm: str, kind: str) -> Optional[dict]:
    f = data()[firm]
    t = f.get(kind)
    if not t:
        return None
    free, first, tiers, day, note = t["ucretsizDk"], t["ilk"], t["kademeler"], f["tarih"], f.get("not") or ""
    after = ("dakikası " if t["birim"] == "dakika" else "") + tl(first)
    o = _over.get(f"{firm}:{kind}")
    if o and o["tarih"] > day:
        free, first, day, note = o["ucretsizDk"], o["ilk"], o["tarih"], "Tarife yeni değişti, firmanın uygulamasından da bak."
        after = ("dakikası " if t["birim"] == "dakika" else "") + tl(first)
        tiers = [[free, f"{free} dk sonra {after}"]]
    return {"firma": firm, "tip": kind.upper(), "ucretsizDk": free, "sonra": after, "ozet": f"{free} dk sonra {after}",
            "kademeler": [{"dk": d, "yazi": y} for d, y in tiers], "not": note, "tarih": day, "kaynak": f["kaynak"]}


def for_station(operator: Optional[str], name: Optional[str], dc: bool = True) -> Optional[dict]:
    firm = firm_of(operator, name)
    return _view(firm, "dc" if dc else "ac") if firm else None


def table() -> list:
    """/prices içindeki liste: uygulama istasyon ayrıntısında firmayı buradan bulur (istasyon başına ek istek yok)."""
    return [{"firma": k, "eslesme": f["eslesme"], "dc": _view(k, "dc"), "ac": _view(k, "ac"), "not": f.get("not") or "",
             "tarih": f["tarih"], "kaynak": f["kaynak"]} for k, f in data().items()]


# ── Aylık kontrol ──────────────────────────────────────────────
async def load() -> None:
    for firm in data():
        for kind in ("dc", "ac"):
            o = await cache.get_json(f"bekleme:{firm}:{kind}")
            if o:
                _over[f"{firm}:{kind}"] = o


async def check(firm: str) -> dict:
    """Firmanın ilk kademesini arar. Dönüş: {"dc": "aynı" | "bulunamadı" | "bekletildi" | "değişti", "ac": ...}"""
    f = data()[firm]
    kinds = [k for k in ("dc", "ac") if f.get(k)]
    unit = "dakika başına ücret" if any(f[k]["birim"] == "dakika" for k in kinds) else "ücretsiz süre bitince kesilen ilk tutar"
    d = await trip_cost._ask(
        f"Türkiye'de {firm} elektrikli araç şarj istasyonlarında şarj bittikten sonra araç çekilmezse alınan işgaliye (bekleme) ücreti bugün "
        f"nedir? DC ve AC için ayrı ayrı: şarj bitince kaç dakika ücretsiz, sonra {unit} kaç TL? Firmanın kendi sitesine ve en az iki "
        "farklı siteye bak.",
        '{"kaynaklar":[{"site":"ornek.com","tarih":"YYYY-AA-GG","dc_sure":0,"dc_tl":0.0,"ac_sure":0,"ac_tl":0.0}]}')
    rows = (d or {}).get("kaynaklar")
    rows = rows if isinstance(rows, list) else []
    today, out = datetime.now(trip_cost.TR).date(), {}
    for k in kinds:
        cur = _view(firm, k)
        o = _over.get(f"{firm}:{k}")
        ilk = o["ilk"] if o and o["tarih"] > f["tarih"] else f[k]["ilk"]
        free = trip_cost.agree(rows, f"{k}_sure", 1, 180, today, 200, 400)
        fee = trip_cost.agree(rows, f"{k}_tl", 0.5, 3000, today, 200, 400)
        if not free or not fee:
            out[k] = "bulunamadı"
            continue
        new = {"ucretsizDk": round(free["tl"]), "ilk": fee["tl"], "tarih": today.isoformat()}
        hold = f"bekleme:hold:{firm}:{k}"
        if new["ucretsizDk"] == cur["ucretsizDk"] and abs(new["ilk"] - ilk) < 0.01:
            await cache.set_json(hold, None, 60)
            out[k] = "aynı"
            continue
        held = await cache.get_json(hold)
        if not held or (held["ucretsizDk"], held["ilk"]) != (new["ucretsizDk"], new["ilk"]):
            await cache.set_json(hold, new, 5 * 86400)
            out[k] = "bekletildi"
            continue
        await cache.set_json(f"bekleme:{firm}:{k}", new, 400 * 86400)
        _over[f"{firm}:{k}"] = new
        out[k] = "değişti"
        await slack.send(f"EVrota bekleme ücreti değişti: {firm} {k.upper()}. Eski: {cur['ozet']}. Yeni: {_view(firm, k)['ozet']}. "
                         f"İki ayrı sorguda aynı geldi, yayında. Kaynak: {', '.join(fee['siteler'])}. Ara kademeler için "
                         f"data/bekleme_ucreti.json elle güncellenmeli: {f['kaynak']}")
    log.info("Bekleme ücreti kontrolü %s: %s", firm, out)
    return out


async def loop() -> None:
    """Saatte bir uyanır; her firmaya ayda bir bakar, uyanışta en fazla bir firma (Gemini çağrıları yayılsın)."""
    await asyncio.sleep(300)
    while True:
        try:
            r = cache.client()
            await load()
            if config.LIVE_PRICES and config.GEMINI_API_KEY and r is not None:
                for firm, f in data().items():
                    if not (f.get("dc") or f.get("ac")) or not await r.set(f"bekleme:done:{firm}", "1", nx=True, ex=EVERY):
                        continue
                    res = await check(firm)
                    if "bekletildi" in res.values():       # yarın bir daha sor; aynı çıkarsa yayına girer
                        await r.expire(f"bekleme:done:{firm}", 86400)
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("Bekleme ücreti kontrol hatası: %s", e)
        await asyncio.sleep(3600)


async def _main() -> None:
    await cache.connect()
    await load()
    for firm in sys.argv[1:] or [k for k, f in data().items() if f.get("dc") or f.get("ac")]:
        print(firm, await check(firm))
    await cache.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(_main())
