"""
Sürücü doluluk bildirimi: "Şu an kaç soket boş?"

Google'ın canlı doluluğu pahalı ve günlük sınırlı. Bunun yerine istasyondaki sürücü tek dokunuşla
boş soket sayısını (0, 1, 2, 3 ve üzeri) ve kuyruk olup olmadığını bildirir. Bildirim CROWD_TTL
(45 dk) boyunca bütün kullanıcılara "12 dk önce bir sürücü bildirdi: 2 boş" diye görünür.
Taze bildirimi olan istasyonlar için Google'a doluluk sorulmaz (grid.crawl).

Kötüye kullanıma karşı: bildiren istasyona CROWD_MAX_DIST_M'den uzaksa kabul edilmez (istasyonun
konumu katalogda varsa), aynı cihaz aynı istasyona 10 dakikada bir, saatte en fazla
REPORTS_PER_DEVICE_HOUR bildirim yapabilir.

Redis:
  crowd:{istasyon}       json {id, free, queue, ts, by}       TTL CROWD_TTL
  crowd_by:{sahip}       hash {reports, helped}               (sahip: "u:<id>" ya da cihaz)
  crowd_seen:{bildirim}  set  bildirimi gören sahipler (1 gün) "N sürücüye yardım etti" sayacı için
"""
import json
import time
import uuid
from typing import Optional

from . import cache, config, db, places, reliability

KEEP = 400 * 86400


class TooFar(Exception):
    pass


def _fresh(d: dict, now: float) -> bool:
    return now - float(d.get("ts", 0)) <= config.CROWD_TTL


async def add(station_id: str, owner: str, device: str, free: int, queue: bool,
              lat: Optional[float], lng: Optional[float]) -> dict:
    r = cache.client()
    if r is None:
        raise RuntimeError("redis yok")
    pt = await db.station_point(station_id)
    if pt and lat is not None and lng is not None:
        d = places.distance_m(lat, lng, pt[0], pt[1])
        if d > config.CROWD_MAX_DIST_M:
            raise TooFar(int(d))
    n = await cache.incr(f"crowdl:{device}:{int(time.time() // 3600)}", 3700)
    if n > config.REPORTS_PER_DEVICE_HOUR:
        return {"ok": False, "limited": True}
    if not await r.set(f"crowd_dev:{device}:{station_id}", "1", ex=600, nx=True):
        return {"ok": True, "throttled": True}
    rec = {"id": uuid.uuid4().hex[:16], "free": int(free), "queue": bool(queue), "ts": int(time.time()), "by": owner}
    await r.set(f"crowd:{station_id}", json.dumps(rec), ex=config.CROWD_TTL)
    await r.hincrby(f"crowd_by:{owner}", "reports", 1)
    await r.expire(f"crowd_by:{owner}", KEEP)
    # Soket boşsa ya da kuyruk varsa istasyon çalışıyor demektir (güvenilirlik puanına iyi örnek)
    await reliability.add_report(station_id, "Calisiyor")
    notified = 0
    if free > 0:                      # "Boşalınca haber ver" diyenlere hemen haber (Google'a sormadan)
        try:
            from . import watch
            notified = await watch.notify_free(station_id, int(free), exclude=owner)
        except Exception:
            pass
    return {"ok": True, "id": rec["id"], "notified": notified}


async def attach(stations: list) -> None:
    """Taze sürücü bildirimini istasyona ekler. Google verisinden yeniyse doluluğu bildirimle değiştirir."""
    r = cache.client()
    if r is None or not stations:
        return
    try:
        pipe = r.pipeline(transaction=False)
        for s in stations:
            pipe.get(f"crowd:{s['id']}")
        raws = await pipe.execute()
    except Exception:
        return
    now = time.time()
    for s, raw in zip(stations, raws):
        if not raw:
            continue
        try:
            d = json.loads(raw)
        except Exception:
            continue
        if not _fresh(d, now):
            continue
        ts = int(d["ts"])
        s["crowd"] = {"id": d["id"], "free": d["free"], "queue": d["queue"], "ts": ts,
                      "agoMin": max(0, int((now - ts) // 60))}
        upd = s.get("updated")
        if upd is None or ts > int(upd):
            total = s.get("totalCount") or 0
            s["availableCount"] = min(d["free"], total) if total > 0 else d["free"]
            s["updated"] = ts
            s["availSource"] = "crowd"
            for c in s.get("connectors") or []:       # soket bazındaki eski Google verisi artık geçerli değil
                if isinstance(c, dict) and "available" in c:
                    c["available"] = None


async def mark_seen(stations: list, viewer: str) -> None:
    """Bildirimi gören her yeni sürücü, bildirenin "yardım ettin" sayacını bir artırır (bildiren kendisi hariç)."""
    r = cache.client()
    seen = [s for s in stations if s.get("crowd")]
    if r is None or not seen:
        return
    try:
        pipe = r.pipeline(transaction=False)
        for s in seen:
            pipe.get(f"crowd:{s['id']}")
        raws = await pipe.execute()
        for raw in raws:
            if not raw:
                continue
            d = json.loads(raw)
            if d.get("by") == viewer:
                continue
            k = f"crowd_seen:{d['id']}"
            if await r.sadd(k, viewer):
                await r.expire(k, 86400)
                await r.hincrby(f"crowd_by:{d['by']}", "helped", 1)
    except Exception:
        pass   # sayaç kritik değil


async def all_fresh(ids: list) -> bool:
    """Hücredeki bütün istasyonların taze sürücü bildirimi var mı (varsa Google'a doluluk sorulmaz)."""
    r = cache.client()
    if r is None or not ids:
        return False
    pipe = r.pipeline(transaction=False)
    for i in ids:
        pipe.exists(f"crowd:{i}")
    return all(await pipe.execute())


async def stats(owner: str) -> dict:
    r = cache.client()
    if r is None:
        return {"reports": 0, "helped": 0}
    raw = await r.hgetall(f"crowd_by:{owner}")
    return {"reports": int(raw.get("reports", 0)), "helped": int(raw.get("helped", 0))}


async def merge(src: str, dst: str) -> None:
    """Girişte cihazın sayaçları hesaba taşınır."""
    r = cache.client()
    if r is None or src == dst:
        return
    try:
        raw = await r.hgetall(f"crowd_by:{src}")
        for k, v in raw.items():
            await r.hincrby(f"crowd_by:{dst}", k, int(v))
        if raw:
            await r.expire(f"crowd_by:{dst}", KEEP)
            await r.delete(f"crowd_by:{src}")
    except Exception:
        pass


async def forget(owner: str) -> None:
    r = cache.client()
    if r is not None:
        try:
            await r.delete(f"crowd_by:{owner}")
        except Exception:
            pass
