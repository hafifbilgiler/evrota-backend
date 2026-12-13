"""
İstasyon güvenilirlik puanı (son 30 gün): "Bu istasyon yüzde 92 çalışır".
İki kaynak birleşir:
  - Sürücü bildirimleri: "çalışıyor" iyi, "arızalı" ve "kapalı" kötü sayılır ("kuyruk" puanı etkilemez)
  - Google'ın anlık verisindeki arızalı soket oranı (doluluk kaydıyla aynı anda, 15 dakikada bir örnek)
Redis: rel:{istasyon} hash, alanlar "{gün}:{ok|bad|o|t|s}". 30 günden eski alanlar okunurken silinir.
Yeterli veri yoksa puan verilmez (yanlış izlenim olmasın).
"""
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from . import cache

TR = timezone(timedelta(hours=3))
DAYS = 30
TTL = 35 * 86400


def _day(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(ts or time.time(), TR).strftime("%Y%m%d")


async def add_report(station_id: str, typ: str) -> None:
    field = {"Calisiyor": "ok", "Arizali": "bad", "Kapali": "bad"}.get(typ)
    r = cache.client()
    if r is None or field is None:
        return
    try:
        k = f"rel:{station_id}"
        await r.hincrby(k, f"{_day()}:{field}", 1)
        await r.expire(k, TTL)
    except Exception:
        pass


def socket_sample(s: dict) -> Optional[tuple]:
    """Google verisinde arızalı soket bilgisi varsa (arızalı, toplam)."""
    oos, total, known = 0, 0, False
    for c in s.get("connectors") or []:
        if c.get("outOfService") is not None:
            known = True
            oos += int(c.get("outOfService") or 0)
        total += int(c.get("count") or 0)
    return (oos, total) if known and total > 0 else None


def add_socket_sample(pipe, station_id: str, oos: int, total: int) -> None:
    k = f"rel:{station_id}"
    d = _day()
    pipe.hincrby(k, f"{d}:o", oos)
    pipe.hincrby(k, f"{d}:t", total)
    pipe.hincrby(k, f"{d}:s", 1)
    pipe.expire(k, TTL)


def score(raw: dict) -> tuple:
    """(puan sözlüğü ya da None, silinecek eski alanlar)."""
    cutoff = _day(time.time() - DAYS * 86400)
    sums = {"ok": 0, "bad": 0, "o": 0, "t": 0, "s": 0}
    stale = []
    for f, v in (raw or {}).items():
        f = f.decode() if isinstance(f, bytes) else f
        day, _, kind = f.partition(":")
        if day < cutoff:
            stale.append(f)
            continue
        if kind in sums:
            try:
                sums[kind] += int(v)
            except Exception:
                pass
    parts = []
    reps = sums["ok"] + sums["bad"]
    if reps >= 2:
        parts.append(((sums["ok"] + 1) / (reps + 2), min(1.0, reps / 5)))
    if sums["s"] >= 12 and sums["t"] > 0:
        parts.append((1 - sums["o"] / sums["t"], 1.0))
    if not parts:
        return None, stale
    pct = round(100 * sum(v * w for v, w in parts) / sum(w for _, w in parts))
    label = "Güvenilir" if pct >= 90 else ("Genelde çalışıyor" if pct >= 70 else "Sık arıza bildiriliyor")
    return {"pct": pct, "label": label, "reports": reps, "bad": sums["bad"]}, stale


async def attach(stations: list) -> None:
    """Listedeki istasyonlara "reliability" ekler (tek Redis turu)."""
    r = cache.client()
    if r is None or not stations:
        return
    try:
        pipe = r.pipeline()
        for s in stations:
            pipe.hgetall(f"rel:{s['id']}")
        raws = await pipe.execute()
        clean = r.pipeline()
        dirty = False
        for s, raw in zip(stations, raws):
            sc, stale = score(raw)
            if sc:
                s["reliability"] = sc
            if stale:
                clean.hdel(f"rel:{s['id']}", *stale)
                dirty = True
        if dirty:
            await clean.execute()
    except Exception:
        pass   # puan kritik değil
