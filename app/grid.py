"""
Izgara tarama: "çember içindeki TÜM istasyonlar".

Google'ın yakın arama uç noktası tek seferde en yakın 20 istasyonu verir. Yoğun bölgelerde (ör. Kozyatağı,
Ataşehir) 5 km içinde yüzlerce istasyon olduğu için tek aramayla çoğu kaçar. Burada harita sabit hücrelere
bölünür (en büyüğü yaklaşık 2,2 km); bir hücre 20 sonuçla dolu dönerse 4 küçük hücreye bölünüp yeniden aranır
(en küçük yaklaşık 280 m). Bulunan her istasyon kataloğa (PostgreSQL) yazılır, uygulama çember içini katalogdan alır.

- Konumlar 7 gün geçerli (hücre o süre içinde yeniden taranmaz).
- Doluluk: kullanıcıya yakın hücreler (GRID_AVAIL_NEAR_M) GRID_AVAIL_TTL saniyede bir yenilenir.
- Her istek en fazla GRID_REQ_BUDGET Google çağrısı bekler; kalanlar arka planda taranır (yanıt "complete": false).
- Tüm çağrılar günlük Places sınırına (DAILY_PLACES_CAP) sayılır.
"""
import asyncio
import logging
import math
import time
from datetime import datetime, timezone
from typing import Optional

import httpx

from . import cache, config, db, occupancy, places

log = logging.getLogger("evrota.grid")

BASE = 0.02          # en büyük hücre: 0.02 derece (yaklaşık 2,2 km)
MAX_LEVEL = 3        # 0.0025 derece (yaklaşık 280 m)
LOC_TTL = 7 * 86400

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


async def _spend() -> bool:
    """Günlük Google sınırından bir çağrı düş. Sınır aşıldıysa False."""
    used = await cache.incr(f"cap:{datetime.now(timezone.utc).strftime('%Y%m%d')}", 90000)
    if used > config.DAILY_PLACES_CAP:
        log.warning("Günlük Places sınırı aşıldı (%d), tarama durdu", used)
        return False
    return True


async def _search_cell(client: httpx.AsyncClient, key: str) -> Optional[list]:
    clat, clng, r = center_radius(key)
    async with _sem:
        if not await _spend():
            return None
        found = await places.nearby_once(client, clat, clng, r)
    if found is None:
        return None
    await db.upsert_stations(found)
    try:
        await occupancy.record(found)
    except Exception:
        pass
    return found


async def crawl(key: str, client: httpx.AsyncClient, budget: list, refresh_avail: bool = False,
                split_ok: bool = True) -> bool:
    """
    Hücreyi tara (gerekirse alt hücrelere in). budget: [kalan çağrı] (paylaşılan sayaç).
    Bütçe biterse kalan hücreleri arka plan kuyruğuna atar. Dönüş: hücre tamamen tarandı mı.
    """
    state = await cache.get_json(f"gc:{key}")
    now = int(time.time())
    if state and state.get("s") == "split":
        res = await asyncio.gather(*[crawl(ch, client, budget, refresh_avail, split_ok) for ch in children(key)])
        return all(res)
    fresh_avail = state and now - int(state.get("a", 0)) < config.GRID_AVAIL_TTL
    if state and state.get("s") == "done" and (not refresh_avail or fresh_avail):
        return True
    if budget[0] <= 0:
        enqueue(key, split_ok)
        return False
    budget[0] -= 1
    found = await _search_cell(_client_or(client), key)
    if found is None:
        return False
    level = _parse(key)[0]
    if len(found) >= 20 and split_ok and level < MAX_LEVEL and not (state and state.get("s") == "done"):
        await cache.set_json(f"gc:{key}", {"s": "split", "t": now}, LOC_TTL)
        res = await asyncio.gather(*[crawl(ch, client, budget, refresh_avail, split_ok) for ch in children(key)])
        return all(res)
    # Boş hücre (istasyon yok) daha uzun süre geçerli
    await cache.set_json(f"gc:{key}", {"s": "done", "t": now, "a": now, "n": len(found)}, LOC_TTL if found else 4 * LOC_TTL)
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


async def stations_in_circle(lat: float, lng: float, radius: int, operator: Optional[str] = None) -> dict:
    """Çember içindeki katalog istasyonları; eksik hücreler bütçe kadar hemen, kalanı arka planda taranır."""
    keys = cells_for_circle(lat, lng, radius)
    budget = [config.GRID_REQ_BUDGET]
    complete = True
    # Bölgeye ilk kez bakılıyorsa: hızlı geniş arama (yakın 20 + metin 60) ile ilk ekran dolu gelsin,
    # ızgara taraması geri kalanını tamamlar.
    seed = f"gseed:{cell_of(0, lat, lng)}:{min(30, radius // 5000 * 5)}"

    async def work():
        nonlocal complete
        if not await cache.exists(seed):
            quick = await places.search_stations(lat, lng, radius)
            if quick is not None:
                for _ in range(max(1, quick.get("calls", 1))):
                    await _spend()
                await db.upsert_stations(quick["stations"])
                await cache.set_json(seed, 1, LOC_TTL)
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0)) as client:
            for key in keys:
                clat, clng, _ = center_radius(key)
                dist = places.distance_m(lat, lng, clat, clng)
                ok = await crawl(key, client, budget, refresh_avail=dist <= config.GRID_AVAIL_NEAR_M,
                                 split_ok=dist <= config.GRID_SPLIT_NEAR_M)
                complete = complete and ok

    # Uygulama beklemesin: süre dolarsa elde olanla dön, kalan hücreler arka planda taranır
    try:
        await asyncio.wait_for(work(), timeout=config.GRID_REQ_TIMEOUT)
    except asyncio.TimeoutError:
        complete = False
        for key in keys:
            clat, clng, _ = center_radius(key)
            enqueue(key, places.distance_m(lat, lng, clat, clng) <= config.GRID_SPLIT_NEAR_M)
    dlat = radius / 111320.0
    dlng = radius / (111320.0 * max(0.2, math.cos(math.radians(lat))))
    rows = await db.stations_in_box(lat - dlat, lat + dlat, lng - dlng, lng + dlng)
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
