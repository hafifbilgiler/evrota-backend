"""
Bir yerin hangi ilde olduğu.
  - Şarj istasyonu: adresindeki "İlçe/İl" yazısından, yoksa il sınırlarından.
  - Varış yeri: Google'ın verdiği adres bileşenlerinden (Place Details, ucuz kademe, ayda 10.000 ücretsiz, 30 gün önbellek);
    haritadan işaretlenen ev/iş için il sınırlarından (data/iller.json, Natural Earth, kamu malı).
Bulunamazsa None; uygulama şehir rehberi düğmesini göstermez.
"""
import json
import logging
import math
import os
import re
import time
from typing import Optional

import httpx

from . import cache, config

log = logging.getLogger("evrota.iller")
PLACE_DAILY = 200
_polys: Optional[dict] = None
_names: Optional[dict] = None
_ALIAS = {"icel": "Mersin", "afyon": "Afyonkarahisar", "maras": "Kahramanmaraş", "k.maras": "Kahramanmaraş", "urfa": "Şanlıurfa",
          "antep": "Gaziantep", "izmit": "Kocaeli", "adapazari": "Sakarya", "antakya": "Hatay"}


def norm(s: str) -> str:
    """Türkçe harfleri sadeleştirir: "Şanlıurfa", "SANLIURFA" → "sanliurfa" """
    s = (s or "").replace("İ", "i").replace("I", "i").lower()
    return s.translate(str.maketrans("çğıöşüâîû", "cgiosuaiu")).replace("\u0307", "").strip()


def polys() -> dict:
    global _polys
    if _polys is None:
        with open(os.path.join(config.DATA_DIR, "iller.json"), encoding="utf-8") as f:
            _polys = json.load(f)["iller"]
    return _polys


def canonical(name: Optional[str]) -> Optional[str]:
    """Yazılışı farklı il adını doğru yazıma çevirir; il değilse None."""
    global _names
    if _names is None:
        _names = {norm(n): n for n in polys()}
    n = norm(name or "")
    return _names.get(n) or _ALIAS.get(n)


def from_address(address: Optional[str]) -> Optional[str]:
    """Adresin sonundan başa doğru ilk il adı: "… 34000 Tavşanlı/Kütahya, Türkiye" → Kütahya"""
    for part in reversed(re.split(r"[/,\-()]", address or "")):
        part = re.sub(r"\d+", " ", part).strip()
        hit = canonical(part) or canonical(part.split()[-1] if part.split() else "")
        if hit:
            return hit
    return None


def _inside(ring: list, lat: float, lng: float) -> bool:
    ok, j = False, len(ring) - 1
    for i in range(len(ring)):
        (yi, xi), (yj, xj) = ring[i], ring[j]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            ok = not ok
        j = i
    return ok


def _edge_km(ring: list, lat: float, lng: float) -> float:
    kx, best = 111.32 * math.cos(math.radians(lat)), 1e9
    pts = [((x - lng) * kx, (y - lat) * 110.57) for y, x in ring]
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = max(0.0, min(1.0, -(ax * dx + ay * dy) / L)) if L else 0.0
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def distance_km(il: str, lat: float, lng: float) -> float:
    """Noktanın ilin sınırına uzaklığı; içindeyse 0."""
    rings = polys().get(il) or []
    return 0.0 if any(_inside(r, lat, lng) for r in rings) else min((_edge_km(r, lat, lng) for r in rings), default=1e9)


def at(lat: float, lng: float) -> Optional[str]:
    """Koordinatın ili. Sınırlar sadeleştirilmiş olduğu için kıyıda 15 km pay bırakılır; yurt dışı None."""
    for il, rings in polys().items():
        if any(_inside(r, lat, lng) for r in rings):
            return il
    il, km = min(((n, distance_km(n, lat, lng)) for n in polys()), key=lambda x: x[1])
    return il if km <= 15 else None


async def of_place(place_id: str) -> Optional[dict]:
    """Google yer kimliğinden {"il", "ilce"}. Yurt dışıysa ya da alınamazsa None."""
    if not place_id or not config.ROUTES_KEY:
        return None
    ck = f"placeil:{place_id}"
    hit = await cache.get_json(ck)
    if hit is not None:
        return hit or None
    if await cache.incr(f"placeilcap:{time.strftime('%Y%m%d', time.gmtime())}", 90000) > PLACE_DAILY:
        return None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(4.0, connect=2.0)) as client:
            r = await client.get(f"https://places.googleapis.com/v1/places/{place_id}", params={"languageCode": "tr"},
                                 headers={"X-Goog-Api-Key": config.ROUTES_KEY, "X-Goog-FieldMask": "addressComponents"})
        if r.status_code != 200:
            log.warning("Varış adresi HTTP %s: %s", r.status_code, r.text[:200])
            return None
        comp = {t: c.get("longText") or "" for c in r.json().get("addressComponents") or [] for t in c.get("types") or []}
        il = canonical(comp.get("administrative_area_level_1"))
        out = {"il": il, "ilce": comp.get("administrative_area_level_2") or comp.get("locality") or ""} if il else {}
        await cache.set_json(ck, out, 30 * 86400)
        return out or None
    except Exception as e:
        log.warning("Varış adresi alınamadı: %s", e)
        return None
