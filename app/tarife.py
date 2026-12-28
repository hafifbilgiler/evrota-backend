"""
Şarj firmalarının tarifesi (TL/kWh). Başlangıç değerleri k8s/20-configmap-prices.yaml'da; buradan sonra haftada bir kendiliğinden bakılır.

Yöntem bekleme ücretiyle aynı: Gemini + Google Search; iki ayrı site aynı rakamı söylemeden kabul edilmez. Kayıtlı fiyatla aynıysa
yalnızca doğrulama tarihi yenilenir. Farklıysa ertesi gün bir daha sorulur, yine aynı çıkarsa yayına girer ve Slack'e yazılır.

Sınama (ana sunucuda):  kubectl -n evrota exec deploy/evrota-api -- python -m app.tarife ZES Trugo
"""
import asyncio
import logging
import sys
from datetime import datetime
from typing import Optional

from . import cache, config, slack, trip_cost

log = logging.getLogger("evrota.tarife")
EVERY = 7 * 86400
LIMITS = {"ac": (4.0, 30.0), "dc": (6.0, 45.0)}
FIELD = {"ac": "acTlKwh", "dc": "dcTlKwh"}


def _key(firm: str, kind: str) -> str:
    return f"tarife:{firm}:{kind}"


async def apply(ch: dict) -> dict:
    """ConfigMap'teki firma listesine canlı fiyatı ve doğrulama tarihini işler."""
    if cache.client() is None:
        return ch
    out = []
    for o in ch.get("operators") or []:
        o = dict(o)
        days = []
        for k, f in FIELD.items():
            p = await cache.get_json(_key(o.get("name", ""), k))
            if not p or not isinstance(o.get(f), (int, float)):
                continue
            if abs(p["tl"] - o[f]) >= 0.01:
                o[f] = p["tl"]
                o.pop("not", None)                 # not eski rakamlardan söz ediyor olabilir
            days.append(p["tarih"])
        if days:
            o["tarih"] = min(days)
        out.append(o)
    ch = {**ch, "operators": out}
    for f, avg in (("dcTlKwh", "dcAvgTlKwh"), ("acTlKwh", "acAvgTlKwh")):
        v = [o[f] for o in out if isinstance(o.get(f), (int, float))]
        if v and any(o.get("tarih") for o in out):
            ch[avg] = round(sum(v) / len(v), 2)
    return ch


async def check(firm: str, now: dict) -> dict:
    """now: {"ac": kayıtlı fiyat, "dc": …}. Dönüş: {"dc": "aynı" | "bulunamadı" | "bekletildi" | "değişti", …}"""
    d = await trip_cost._ask(
        f"Türkiye'de {firm} elektrikli araç şarj istasyonlarının bugün geçerli şarj ücreti kaç TL/kWh? AC şarj ve standart DC hızlı şarj için "
        "ayrı ayrı yaz (üyelik indirimi olmadan, KDV dahil). DC'de güce göre kademe varsa en yaygın, standart olan kademeyi yaz, çok yüksek güç (HPC) "
        "fiyatını ayrıca belirt. Firmanın kendi sitesine ve en az iki farklı siteye bak.",
        '{"kaynaklar":[{"site":"ornek.com","tarih":"YYYY-AA-GG","ac":0.0,"dc":0.0}]}')
    rows = (d or {}).get("kaynaklar")
    rows = rows if isinstance(rows, list) else []
    today, out = datetime.now(trip_cost.TR).date(), {}
    for k in now:
        got = trip_cost.agree(rows, k, *LIMITS[k], today, 45, 60)
        if not got:
            out[k] = "bulunamadı"
            continue
        new, hold = {"tl": got["tl"], "tarih": today.isoformat(), "siteler": got["siteler"]}, f"tarife:hold:{firm}:{k}"
        if abs(new["tl"] - now[k]) < 0.01:
            await cache.set_json(_key(firm, k), new, 200 * 86400)
            await cache.set_json(hold, None, 60)
            out[k] = "aynı"
            continue
        held = await cache.get_json(hold)
        if not held or abs(held["tl"] - new["tl"]) >= 0.01:
            await cache.set_json(hold, new, 5 * 86400)
            out[k] = "bekletildi"
            continue
        await cache.set_json(_key(firm, k), new, 200 * 86400)
        out[k] = "değişti"
        await slack.send(f"EVrota şarj tarifesi değişti: {firm} {k.upper()} {now[k]:g} TL'den {new['tl']:g} TL'ye. İki ayrı sorguda aynı geldi, "
                         f"uygulamada ve sitede yayında. Kaynak: {', '.join(new['siteler'])}")
    log.info("Şarj tarifesi %s: %s", firm, out)
    return out


async def current() -> dict:
    ch = await apply((trip_cost._file().get("charging") or {}))
    return {o["name"]: {k: float(o[f]) for k, f in FIELD.items() if isinstance(o.get(f), (int, float))} for o in ch.get("operators") or [] if o.get("name")}


async def loop() -> None:
    """Saatte bir uyanır, uyanışta en fazla bir firmaya bakar; her firmaya haftada bir sıra gelir."""
    await asyncio.sleep(420)
    while True:
        try:
            r = cache.client()
            if config.LIVE_PRICES and config.GEMINI_API_KEY and r is not None:
                for firm, now in (await current()).items():
                    if not now or not await r.set(f"tarife:done:{firm}", "1", nx=True, ex=EVERY):
                        continue
                    res = await check(firm, now)
                    if "bekletildi" in res.values():
                        await r.expire(f"tarife:done:{firm}", 86400)
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("Şarj tarifesi kontrol hatası: %s", e)
        await asyncio.sleep(3600)


async def _main() -> None:
    await cache.connect()
    now = await current()
    for firm in sys.argv[1:] or list(now):
        print(firm, now.get(firm), await check(firm, now[firm]) if now.get(firm) else "listede yok")
    await cache.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(_main())
