"""
Izgara tarama: "çember içindeki TÜM istasyonlar".

Google'ın yakın arama uç noktası tek seferde en yakın 20 istasyonu verir. Yoğun bölgelerde (ör. Kozyatağı,
Ataşehir) 5 km içinde yüzlerce istasyon olduğu için tek aramayla çoğu kaçar. Burada harita sabit hücrelere
bölünür (en büyüğü yaklaşık 2,2 km); bir hücre 20 sonuçla dolu dönerse 4 küçük hücreye bölünüp yeniden aranır
(en küçük yaklaşık 280 m). Bulunan her istasyon kataloğa (PostgreSQL) yazılır, uygulama çember içini katalogdan alır.

İki kademe (maliyet):
- Katalog: ad, adres, konum. Ucuz "Pro" kademe (ayda 5.000 ücretsiz). GRID_LOC_DAYS gün geçerli.
- Canlı: soket, kW ve doluluk. Pahalı "Enterprise + Atmosphere" kademe (ayda 1.000 ücretsiz). Sadece:
  * kullanıcıya GRID_CONN_NEAR_M içindeki hücrelerde soket bilgisi hiç alınmadıysa ya da GRID_LOC_DAYS geçtiyse (bir kez),
  * GRID_AVAIL_NEAR_M içindeki hücrelerde doluluk GRID_AVAIL_TTL'den eskiyse.
  Sonuç bütün kullanıcılara ortaktır: aynı semte 100 kişi baksa da Google'a bir kez sorulur.
- Günlük sınırlar: katalog DAILY_PLACES_CAP, canlı DAILY_LIVE_CAP. Canlı sınır dolunca katalog kademesiyle devam edilir.
- Her istek en fazla GRID_REQ_BUDGET Google çağrısı bekler; kalanlar arka planda taranır (yanıt "complete": false).
"""
import asyncio
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from . import cache, config, crowd, db, epdk, occupancy, places

log = logging.getLogger("evrota.grid")

BASE = 0.02          # en büyük hücre: 0.02 derece (yaklaşık 2,2 km)
MAX_LEVEL = 3        # 0.0025 derece (yaklaşık 280 m)
LOC_TTL = config.GRID_LOC_DAYS * 86400

_queue: "asyncio.Queue" = asyncio.Queue()
_queued: set = set()
_worker: Optional[asyncio.Task] = None
_sem = asyncio.Semaphore(4)


def _size(level: int) -> float:
    return BASE / (2 ** level)


def cell_of(level: int, lat: float, lng: float) -> str:
    s = _size(level)
    return f"{level}:{math.floor(lat / s)}:{math.floor(lng / s)}"


def _parse(key: str):
    l, i, j = key.split(":")
    return int(l), int(i), int(j)


def bounds(key: str):
    l, i, j = _parse(key)
    s = _size(l)
    return i * s, (i + 1) * s, j * s, (j + 1) * s


def center_radius(key: str):
    la1, la2, lo1, lo2 = bounds(key)
    clat, clng = (la1 + la2) / 2, (lo1 + lo2) / 2
    h = (la2 - la1) * 111320.0
    w = (lo2 - lo1) * 111320.0 * math.cos(math.radians(clat))
    return clat, clng, int(math.sqrt(h * h + w * w) / 2) + 30


def children(key: str) -> list:
    l, i, j = _parse(key)
    return [f"{l + 1}:{2 * i + di}:{2 * j + dj}" for di in (0, 1) for dj in (0, 1)]


def cells_for_circle(lat: float, lng: float, radius: int) -> list:
    """Çembere değen en büyük hücreler, merkeze yakın olan önce."""
    dlat = radius / 111320.0
    dlng = radius / (111320.0 * max(0.2, math.cos(math.radians(lat))))
    s = _size(0)
    out = []
    for i in range(math.floor((lat - dlat) / s), math.floor((lat + dlat) / s) + 1):
        for j in range(math.floor((lng - dlng) / s), math.floor((lng + dlng) / s) + 1):
            key = f"0:{i}:{j}"
            la1, la2, lo1, lo2 = bounds(key)
            nlat, nlng = min(max(lat, la1), la2), min(max(lng, lo1), lo2)      # hücrenin merkeze en yakın noktası
            d = places.distance_m(lat, lng, nlat, nlng)
            if d <= radius:
                out.append((d, key))
    out.sort()
    return [k for _, k in out]


async def _spend(live: bool = False) -> bool:
    """Günlük Google sınırından bir çağrı düş (katalog ve canlı ayrı sayılır). Sınır aşıldıysa False."""
    day = datetime.now(timezone.utc).strftime('%Y%m%d')
    key, cap = (f"cap:live:{day}", config.DAILY_LIVE_CAP) if live else (f"cap:{day}", config.DAILY_PLACES_CAP)
    if not live:                     # Mola Rehberi aynı ücretsiz 5.000'den harcar: dünkü aramaları bugünkü katalogdan düşülür
        dun = (datetime.now(timezone.utc) - timedelta(days=1)).strftime('%Y%m%d')
        cap -= min(int(await cache.get_json(f"molacap:{dun}") or 0), config.MOLA_DAILY_CAP)
    used = await cache.incr(key, 90000)
    if used > cap:
        if used == cap + 1:
            log.warning("Günlük Places %s sınırı doldu (%d)", "canlı" if live else "katalog", cap)
        return False
    return True


async def _search_cell(client: httpx.AsyncClient, key: str, live: bool, fallback: bool = True) -> tuple:
    """Hücreyi ara. Dönüş: (bulunanlar ya da None, canlı mı).
    Canlı sınır doluysa: fallback=True ise katalog kademesine düşer, değilse (hücre zaten katalogda) hiç sormaz."""
    clat, clng, r = center_radius(key)
    async with _sem:
        if live and not await _spend(live=True):
            if not fallback:
                return None, False
            live = False
        if not live and not await _spend(live=False):
            return None, False
        found = await places.nearby_once(client, clat, clng, r, live=live)
    if found is None:
        return None, live
    await db.upsert_stations(found)
    if live:
        try:
            await occupancy.record(found)
        except Exception:
            pass
    return found, live


async def crawl(key: str, client: httpx.AsyncClient, budget: list, refresh_avail: bool = False,
                split_ok: bool = True, need_conn: bool = False) -> bool:
    """
    Hücreyi tara (gerekirse alt hücrelere in). budget: [kalan çağrı] (paylaşılan sayaç).
    refresh_avail: doluluk canlı tutulsun (yakın hücre). need_conn: soket/kW bilgisi yoksa alınsın (orta mesafe).
    Bütçe biterse kalan hücreleri arka plan kuyruğuna atar. Dönüş: hücre tamamen tarandı mı.
    Hücre durumu gc:{key}: s (split/done), t (konum zamanı), c (soket bilgisi zamanı), a (doluluk zamanı), n.
    """
    state = await cache.get_json(f"gc:{key}")
    now = int(time.time())
    if state and state.get("s") == "split":
        res = await asyncio.gather(*[crawl(ch, client, budget, refresh_avail, split_ok, need_conn) for ch in children(key)])
        return all(res)
    done = bool(state and state.get("s") == "done")
    n = int(state.get("n", 0)) if state else 0
    # Bu sürümden önceki taramalar hep canlı kademedeydi: c yoksa t kullanılır
    conn_t = int(state.get("c", state.get("t", 0))) if state else 0
    want_avail = refresh_avail and n > 0 and now - int(state.get("a", 0) if state else 0) >= config.GRID_AVAIL_TTL
    want_conn = (refresh_avail or need_conn) and (not done or (n > 0 and now - conn_t >= LOC_TTL))
    if done and not want_avail and not want_conn:
        return True
    # Hücredeki her istasyon için taze sürücü bildirimi varsa doluluk Google'a sorulmaz (maliyet)
    if done and want_avail and not want_conn:
        try:
            la1, la2, lo1, lo2 = bounds(key)
            rows = await db.stations_in_box(la1, la2, lo1, lo2)
            if rows and await crowd.all_fresh([s["id"] for s in rows]):
                return True
        except Exception:
            pass
    if budget[0] <= 0:
        enqueue(key, split_ok)
        return False
    budget[0] -= 1
    found, was_live = await _search_cell(_client_or(client), key, live=want_avail or want_conn, fallback=not done)
    if found is None:
        return done        # sınır doldu ya da hata: eldeki katalog yeterli sayılır
    level = _parse(key)[0]
    if len(found) >= 20 and split_ok and level < MAX_LEVEL and not done:
        await cache.set_json(f"gc:{key}", {"s": "split", "t": now}, LOC_TTL)
        res = await asyncio.gather(*[crawl(ch, client, budget, refresh_avail, split_ok, need_conn) for ch in children(key)])
        return all(res)
    st = {"s": "done", "t": now, "n": len(found),
          "c": now if was_live else (conn_t if done else 0),
          "a": now if was_live else (int(state.get("a", 0)) if state else 0)}
    # Boş hücre (istasyon yok) daha uzun süre geçerli
    await cache.set_json(f"gc:{key}", st, LOC_TTL if found else 4 * LOC_TTL)
    return True


def _client_or(client):
    return client


def enqueue(key: str, split_ok: bool = True) -> None:
    global _worker
    if key in _queued:
        return
    _queued.add(key)
    _queue.put_nowait((key, split_ok))
    if _worker is None or _worker.done():
        _worker = asyncio.create_task(_bg())


async def _bg() -> None:
    """Arka plan: kuyruktaki hücreleri dakikada en fazla GRID_BG_PER_MIN çağrıyla tarar."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=4.0)) as client:
        while not _queue.empty():
            key, split_ok = await _queue.get()
            _queued.discard(key)
            try:
                await crawl(key, client, [config.GRID_BG_PER_MIN], split_ok=split_ok)
            except Exception as e:
                log.warning("Arka plan taraması (%s): %s", key, e)
            await asyncio.sleep(60.0 / max(1, config.GRID_BG_PER_MIN))


async def stations_in_circle(lat: float, lng: float, radius: int, operator: Optional[str] = None,
                            allow_crawl: bool = True) -> dict:
    """Çember içindeki katalog istasyonları; eksik hücreler bütçe kadar hemen, kalanı arka planda taranır.
    allow_crawl=False: Google'a hiç sorulmaz, sadece katalog (AI asistan için anında cevap); eksik hücreler arka plana atılır."""
    keys = cells_for_circle(lat, lng, radius)
    budget = [config.GRID_REQ_BUDGET]
    complete = True
    # Bölgeye ilk kez bakılıyorsa: hızlı geniş arama (yakın 20 + metin 60) ile ilk ekran dolu gelsin,
    # ızgara taraması geri kalanını tamamlar.
    seed = f"gseed:{cell_of(0, lat, lng)}:{min(30, radius // 5000 * 5)}"

    # EPDK kataloğu doluysa: konum ve soket bilgisi oradan gelir, Google sadece yakındaki canlı doluluk için sorulur
    epdk_on = await epdk.ready()

    def needed(key: str) -> bool:
        if not epdk_on:
            return True
        clat, clng, _ = center_radius(key)
        return places.distance_m(lat, lng, clat, clng) <= config.GRID_AVAIL_NEAR_M

    async def work():
        nonlocal complete
        if not epdk_on and not await cache.exists(seed) and await _spend():
            quick = await places.search_stations(lat, lng, radius, catalog=True)   # ucuz kademe
            if quick is not None:
                for _ in range(max(0, quick.get("calls", 1) - 1)):
                    await _spend()
                await db.upsert_stations(quick["stations"])
                await cache.set_json(seed, 1, LOC_TTL)
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0)) as client:
            for key in keys:
                if not needed(key):
                    continue
                clat, clng, _ = center_radius(key)
                dist = places.distance_m(lat, lng, clat, clng)
                ok = await crawl(key, client, budget, refresh_avail=dist <= config.GRID_AVAIL_NEAR_M,
                                 split_ok=dist <= config.GRID_SPLIT_NEAR_M,
                                 need_conn=dist <= config.GRID_CONN_NEAR_M)
                complete = complete and ok

    # Uygulama beklemesin: süre dolarsa elde olanla dön, kalan hücreler arka planda taranır
    try:
        if not allow_crawl:
            raise asyncio.TimeoutError()
        await asyncio.wait_for(work(), timeout=config.GRID_REQ_TIMEOUT)
    except asyncio.TimeoutError:
        complete = False
        for key in keys:
            if not needed(key):
                continue
            clat, clng, _ = center_radius(key)
            enqueue(key, places.distance_m(lat, lng, clat, clng) <= config.GRID_SPLIT_NEAR_M)
    dlat = radius / 111320.0
    dlng = radius / (111320.0 * max(0.2, math.cos(math.radians(lat))))
    rows = await db.stations_in_box(lat - dlat, lat + dlat, lng - dlng, lng + dlng)
    try:
        rows = epdk.merge(rows, await epdk.sites_in_box(lat - dlat, lat + dlat, lng - dlng, lng + dlng))
    except Exception as e:
        log.warning("EPDK birleştirme: %s", e)
    out = []
    for s in rows:
        s["distance"] = places.distance_m(lat, lng, s["lat"], s["lng"])
        if s["distance"] > radius:
            continue
        if operator and s["operator"] != operator:
            continue
        out.append(s)
    out.sort(key=lambda x: x["distance"])
    return {"stations": out, "complete": complete, "calls": config.GRID_REQ_BUDGET - budget[0]}
