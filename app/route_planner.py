"""
Rota planlayıcı: POST /route/plan

1) Google Routes API ile rota (mesafe, süre, çizgi)
2) Places "rota üzerinde arama" ile yol boyunca hızlı şarj istasyonları (uzun rotada parça parça)
3) Araca, mevsime (kış/yaz), otoyol tüketimine göre şarj durakları seçilir:
   - Her durakta varış %'si en az "rezerv" kalır
   - Sadece gerektiği kadar şarj edilir (en fazla %80, DC eğrisi sonrası yavaşlar)
   - Yüksek kW, araca uyan soket, anlık boşluk ve "genelde boş" geçmişi tercih edilir
Google çağrıları (rota + istasyonlar) aynı başlangıç/varış için 24 saat önbellekte.
"""
import hashlib
import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from . import cache, config, news, occupancy, places

log = logging.getLogger("evrota.route")
TR = timezone(timedelta(hours=3))
_ST_FIELDS = ",".join(["places.id", "places.displayName", "places.formattedAddress", "places.location",
                       "places.evChargeOptions", "places.googleMapsUri", "nextPageToken"])


def decode_polyline(s: str) -> list:
    pts, i, lat, lng = [], 0, 0, 0
    while i < len(s):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[i]) - 63; i += 1
                result |= (b & 0x1f) << shift; shift += 5
                if b < 0x20:
                    break
            d = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += d
            else:
                lng += d
        pts.append((lat / 1e5, lng / 1e5))
    return pts


def encode_polyline(pts: list) -> str:
    out, plat, plng = [], 0, 0
    for lat, lng in pts:
        for v, p in ((round(lat * 1e5), plat), (round(lng * 1e5), plng)):
            d = v - p
            d = ~(d << 1) if d < 0 else d << 1
            while d >= 0x20:
                out.append(chr((0x20 | (d & 0x1f)) + 63)); d >>= 5
            out.append(chr(d + 63))
        plat, plng = round(lat * 1e5), round(lng * 1e5)
    return "".join(out)


def _km(a, b) -> float:
    return places.distance_m(a[0], a[1], b[0], b[1]) / 1000.0


def _cum(pts: list) -> list:
    c = [0.0]
    for i in range(1, len(pts)):
        c.append(c[-1] + _km(pts[i - 1], pts[i]))
    return c


def _project(pts: list, cum: list, p) -> tuple:
    """Noktanın rotadaki km'si ve rotaya uzaklığı (km). Basit: en yakın rota noktası."""
    best, bi = 1e9, 0
    step = max(1, len(pts) // 4000)
    for i in range(0, len(pts), step):
        d = _km(pts[i], p)
        if d < best:
            best, bi = d, i
    return cum[bi], best


async def _routes(client, origin: dict, dest: dict, avoid: Optional[dict] = None) -> list:
    """Ana rota + Google'ın önerdiği alternatifler (en fazla 3). avoid: {"avoidTolls","avoidHighways","avoidFerries"}."""
    body = {"origin": origin, "destination": dest, "travelMode": "DRIVE", "computeAlternativeRoutes": True,
            "routingPreference": "TRAFFIC_UNAWARE", "languageCode": "tr", "units": "METRIC"}
    mods = {k: True for k, v in (avoid or {}).items() if v}
    if mods:
        body["routeModifiers"] = mods
    r = await client.post("https://routes.googleapis.com/directions/v2:computeRoutes", json=body,
                          headers={"X-Goog-Api-Key": config.ROUTES_KEY,
                                   "X-Goog-FieldMask": "routes.distanceMeters,routes.duration,routes.polyline.encodedPolyline,routes.legs.endLocation"})
    if r.status_code != 200:
        log.warning("Routes HTTP %s: %s", r.status_code, r.text[:300])
        return []
    out = []
    for x in (r.json().get("routes") or [])[:3]:
        # Çıkış ve varış aynı yerse Google mesafesiz / çizgisiz rota döner: atla (yoksa sunucu hatası olurdu)
        if not x.get("distanceMeters") or not ((x.get("polyline") or {}).get("encodedPolyline")):
            continue
        end = ((x.get("legs") or [{}])[-1].get("endLocation") or {}).get("latLng") or {}
        out.append({"distanceKm": round(x["distanceMeters"] / 1000, 1),
                    "durationMin": round(int(str(x.get("duration", "0s")).rstrip("s") or 0) / 60),
                    "polyline": x["polyline"]["encodedPolyline"],
                    "end": [end.get("latitude"), end.get("longitude")]})
    return out


async def _stations_along(client, pts: list, cum: list, min_kw: int) -> list:
    """Uzun rotayı ~220 km'lik parçalara bölüp her parçada rota üzerinde arama yapar."""
    total = cum[-1]
    seg_len = 220.0
    found = {}
    start = 0.0
    while start < total - 20:
        end = min(total, start + seg_len)
        seg = [p for p, c in zip(pts, cum) if start <= c <= end]
        if len(seg) < 2:
            start = end; continue
        step = max(1, len(seg) // 600)        # çizgiyi sadeleştir
        seg = seg[::step] + [seg[-1]]
        body = {"textQuery": "elektrikli araç şarj istasyonu", "includedType": "electric_vehicle_charging_station",
                "pageSize": 20, "languageCode": "tr",
                "evOptions": {"minimumChargingRateKw": min_kw},
                "searchAlongRouteParameters": {"polyline": {"encodedPolyline": encode_polyline(seg)}}}
        r = await client.post("https://places.googleapis.com/v1/places:searchText", json=body,
                              headers={"X-Goog-Api-Key": config.ROUTES_KEY, "X-Goog-FieldMask": _ST_FIELDS})
        if r.status_code == 200:
            for p in r.json().get("places", []):
                st = places.normalize(p, pts[0][0], pts[0][1])
                if st:
                    found[st["id"]] = st
        else:
            log.warning("Rota üzeri arama HTTP %s: %s", r.status_code, r.text[:200])
        start = end
    out = []
    for st in found.values():
        rkm, off = _project(pts, cum, (st["lat"], st["lng"]))
        if off <= 3.0:
            out.append({**st, "routeKm": round(rkm, 1), "detourKm": round(off, 1)})
    out.sort(key=lambda s: s["routeKm"])
    return out


def _winter() -> bool:
    return datetime.now(TR).month in (11, 12, 1, 2, 3)


async def weather(lat: float, lng: float) -> Optional[dict]:
    """Open-Meteo (ücretsiz, anahtarsız): anlık sıcaklık ve rüzgâr. 1 saat önbellek."""
    ck = f"wx:{round(lat, 1)}:{round(lng, 1)}"
    cached = await cache.get_json(ck)
    if cached:
        return cached
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(6.0, connect=3.0)) as client:
            r = await client.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": round(lat, 2), "longitude": round(lng, 2),
                "current": "temperature_2m,wind_speed_10m", "timezone": "Europe/Istanbul"})
        if r.status_code != 200:
            return None
        cur = r.json().get("current") or {}
        w = {"tempC": round(cur.get("temperature_2m", 15)), "windKmh": round(cur.get("wind_speed_10m", 0))}
        await cache.set_json(ck, w, 3600)
        return w
    except Exception as e:
        log.warning("Hava durumu alınamadı: %s", e)
        return None


def range_factor(temp_c: Optional[float], wind_kmh: Optional[float]) -> float:
    """Otoyolda gerçek menzil / WLTP: 20 °C üstü ≈ 0.70; soğukta ısıtma ve batarya kimyası düşürür; sert rüzgâr az etkiler."""
    if temp_c is None:
        return 0.55 if _winter() else 0.70
    if temp_c >= 20:
        f = 0.70
    elif temp_c >= 10:
        f = 0.66
    elif temp_c >= 0:
        f = 0.60
    elif temp_c >= -10:
        f = 0.53
    else:
        f = 0.48
    if wind_kmh and wind_kmh > 30:
        f *= 0.95
    return f


def _charge_minutes(v: dict, kw: int, from_pct: float, to_pct: float) -> int:
    """%10→80 süresinden orantılı; istasyon araçtan yavaşsa uzar; %80 üstü çok yavaş."""
    base = v["dc10to80Min"] / 70.0           # % başına dakika (araç tam güçte)
    speed = min(1.0, max(0.15, (kw or 50) / max(1, v["dcMaxKw"])))
    a, b = from_pct, min(to_pct, 80)
    m = max(0, b - a) * base / speed
    if to_pct > 80:
        m += (to_pct - 80) * base * 2.5 / speed
    return round(m)


async def plan(device: str, origin: dict, dest: dict, vehicle_id: Optional[str], start_soc: int,
               reserve: int = 10, min_kw: int = 50, route_index: int = 0, limit: Optional[int] = None,
               arrive_soc: Optional[int] = None, avoid: Optional[dict] = None) -> dict:
    """arrive_soc: varışta en az kalması istenen batarya (%). avoid: otoyol / ücretli yol / feribot kullanma."""
    cat = {x["id"]: x for x in news._catalog()}
    v = cat.get(vehicle_id or "")
    if not v:
        return {"error": "Önce aracını seç: Ben, Profil, Aracım"}
    if not config.ROUTES_KEY:
        return {"error": "Rota planlayıcı şu an kullanılamıyor"}

    day = time.strftime("%Y%m%d", time.gmtime())
    avoid = {k: bool(v) for k, v in (avoid or {}).items() if v}
    key_src = json.dumps([origin, dest, min_kw] + ([avoid] if avoid else []), sort_keys=True, ensure_ascii=False)
    gkey = "rp:" + hashlib.sha256(key_src.encode()).hexdigest()[:32]
    routes = await cache.get_json(gkey)
    if not routes:
        limit = limit or config.ROUTE_DAILY_LIMIT
        if await cache.incr(f"rp:d:{device}:{day}", 90000) > limit:
            extra = "" if limit > config.ROUTE_DAILY_LIMIT else " EVrota Premium ile sınırsız rota planlayabilirsin."
            return {"error": f"Bugünkü rota hakkın doldu ({limit}). Yarın tekrar dene.{extra}"}
        async with httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=5.0)) as client:
            routes = await _routes(client, origin, dest, avoid)
        if not routes:
            return {"error": "Rota bulunamadı; varış yerini listeden seç ya da daha açık yaz"}
        await cache.set_json(gkey, routes, 24 * 3600)
    route_index = max(0, min(route_index, len(routes) - 1))
    route = routes[route_index]
    skey = f"{gkey}:st{route_index}"
    stations = await cache.get_json(skey)
    if stations is None:
        pts = decode_polyline(route["polyline"])
        cum = _cum(pts)
        async with httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=5.0)) as client:
            stations = await _stations_along(client, pts, cum, min_kw) if route["distanceKm"] > 60 else []
        await cache.set_json(skey, stations, 24 * 3600)
    winter = _winter()
    # Gerçek hava: başlangıç ve varış noktalarının ortalaması (alınamazsa mevsime göre)
    pts_all = decode_polyline(route["polyline"])
    wx_a = await weather(pts_all[0][0], pts_all[0][1])
    wx_b = await weather(pts_all[-1][0], pts_all[-1][1])
    wxs = [w for w in (wx_a, wx_b) if w]
    temp = sum(w["tempC"] for w in wxs) / len(wxs) if wxs else None
    wind = max(w["windKmh"] for w in wxs) if wxs else None
    factor = range_factor(temp, wind)          # otoyol gerçek menzil / WLTP
    real_range = v["rangeWltp"] * factor
    km_per_pct = real_range / 100.0
    kwh_per_pct = v["batteryKwh"] / 100.0
    total = route["distanceKm"]

    final = max(reserve, arrive_soc or reserve)        # varışta istenen en az batarya
    pos, soc, stops, warnings = 0.0, float(start_soc), [], []
    for _ in range(12):
        reach = pos + (soc - reserve) * km_per_pct
        if soc - (total - pos) / km_per_pct >= final - 0.5:   # küçük yuvarlama farkı yüzünden gereksiz durak olmasın
            break
        window = [s for s in stations if pos + 15 < s["routeKm"] <= reach]
        if not window:
            nxt = next((s for s in stations if s["routeKm"] > pos + 15), None)
            warnings.append(f"{round(pos)}. km'den sonra menzil içinde hızlı şarj istasyonu bulunamadı"
                            + (f"; en yakın istasyon {round(nxt['routeKm'])}. km'de" if nxt else ""))
            break
        far = reach - pos

        def score(s):
            prog = (s["routeKm"] - pos) / max(1, far)          # ne kadar ileride (verimlilik)
            kw = min(s["maxKw"], v["dcMaxKw"]) / max(50, v["dcMaxKw"])
            compat = 1.0 if any(c["type"] in ("CCS2", "Tesla", "NACS") for c in s["connectors"]) or not s["connectors"] else 0.0
            free = 0.15 if (s.get("availableCount") or 0) > 0 else 0.0
            return prog * 1.0 + kw * 0.6 + compat * 0.8 + free - s["detourKm"] * 0.05

        best = max(window, key=score)
        arrive = soc - (best["routeKm"] - pos) / km_per_pct
        # Bu duraktan varışa yetecek kadar (+3 pay); yetmiyorsa üst sınıra kadar. Çok kısa (5 dk'lık) duraklar
        # yerine en az %15 doldurulur: ayrı bir durak daha yapmaktansa bir duraklık şarj daha verimli.
        need_to_dest = max(reserve + 5, final) + (total - best["routeKm"]) / km_per_pct + 3
        cap = 90.0 if final > 20 else 80.0
        target = min(cap, max(arrive + 15, need_to_dest))
        mins = _charge_minutes(v, best["maxKw"], arrive, target)
        stops.append({
            "id": best["id"], "name": best["name"], "operator": best["operator"], "address": best["address"],
            "lat": best["lat"], "lng": best["lng"], "maxKw": best["maxKw"], "available": best.get("availableCount"),
            "total": best.get("totalCount"), "routeKm": best["routeKm"], "detourKm": best["detourKm"],
            "arriveSoc": round(arrive), "departSoc": round(target), "chargeMin": mins,
            "kwh": round((target - arrive) * kwh_per_pct, 1)})
        pos, soc = best["routeKm"], target

    arrive_dest = soc - (total - pos) / km_per_pct
    # Doluluk geçmişi (varsa): durak saatinde genelde ne kadar boş
    for s in stops:
        pat = await occupancy.pattern(s["id"])
        if pat and pat.get("enough"):
            s["usuallyFree"] = pat.get("now")
    price = None
    try:
        with open(config.PRICES_FILE, encoding="utf-8") as f:
            price = (json.load(f).get("charging") or {}).get("dcAvgTlKwh")
    except Exception:
        pass
    kwh_total = sum(s["kwh"] for s in stops)
    charge_total = sum(s["chargeMin"] for s in stops)
    return {
        "vehicle": f'{v["brand"]} {v["model"]}', "winter": winter, "realRangeKm": round(real_range),
        "distanceKm": total, "driveMin": route["durationMin"], "polyline": route["polyline"],
        "routeIndex": route_index,
        "alternatives": [{"index": i, "distanceKm": r["distanceKm"], "durationMin": r["durationMin"],
                          "polyline": r["polyline"]} for i, r in enumerate(routes)],
        "stops": stops, "chargeMin": charge_total, "totalMin": route["durationMin"] + charge_total,
        "arriveSoc": round(arrive_dest), "arriveTarget": final, "kwh": round(kwh_total, 1),
        "costTl": round(kwh_total * price) if isinstance(price, (int, float)) else None,
        "stationsFound": len(stations), "warnings": warnings,
        "weather": None if temp is None else {"tempC": round(temp), "windKmh": wind},
        "assumptions": (f"Hava {round(temp)}°C" + (f", rüzgâr {wind} km/s" if wind and wind > 30 else "") if temp is not None
                        else ("Kış" if winter else "Yaz")) + f", otoyol, menzil yaklaşık {round(real_range)} km, rezerv %{reserve}",
    }


async def autocomplete(q: str, lat: Optional[float], lng: Optional[float]) -> list:
    """Places Autocomplete (New): 3+ harfte varış önerileri (Türkiye). 1 gün önbellek."""
    q = q.strip()[:80]
    if len(q) < 3 or not config.ROUTES_KEY:
        return []
    ck = "ac:" + hashlib.sha256(q.lower().encode()).hexdigest()[:24]
    cached = await cache.get_json(ck)
    if cached is not None:
        return cached
    body = {"input": q, "includedRegionCodes": ["tr"], "languageCode": "tr"}
    if lat is not None and lng is not None:
        body["locationBias"] = {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": 50000.0}}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(6.0, connect=3.0)) as client:
            r = await client.post("https://places.googleapis.com/v1/places:autocomplete", json=body,
                                  headers={"X-Goog-Api-Key": config.ROUTES_KEY})
        if r.status_code != 200:
            log.warning("Autocomplete HTTP %s: %s", r.status_code, r.text[:200])
            return []
        out = []
        for sgg in r.json().get("suggestions", [])[:6]:
            p = sgg.get("placePrediction") or {}
            if not p.get("placeId"):
                continue
            fmt = p.get("structuredFormat") or {}
            out.append({"placeId": p["placeId"], "text": (p.get("text") or {}).get("text", ""),
                        "main": (fmt.get("mainText") or {}).get("text", ""),
                        "secondary": (fmt.get("secondaryText") or {}).get("text", "")})
        await cache.set_json(ck, out, 86400)
        return out
    except Exception as e:
        log.warning("Autocomplete hatası: %s", e)
        return []
