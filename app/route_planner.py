"""
Rota planlayıcı: POST /route/plan

1) Google Routes API ile rota (mesafe, süre, çizgi)
2) Places "rota üzerinde arama" ile yol boyunca hızlı şarj istasyonları (uzun rotada parça parça)
3) Enerji: araç menzili x hava (sıcaklık, rüzgâr) x ortalama hız, üstüne rota boyunca yokuş/iniş
   (Open-Meteo yükseklik verisi, ücretsiz; inişte rejenerasyonla kısmen geri kazanılır)
4) Durak seçimi en kısa TOPLAM süreye göre (en iyi yol araması, açgözlü değil):
   şarj süresi (istasyon ve araç gücü, %80 üstü yavaş) + durak başına park/bağlanma payı + sapma süresi
   + dolu istasyonda bekleme ihtimali. Her durakta varış en az "rezerv"; varışta istenen batarya korunur.
   Uygun yol bulunamazsa eski açgözlü yönteme düşülür (uyarılarla).
5) Maliyet: her durak kendi firmasının tarifesiyle (yoksa ortalama).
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

from . import cache, config, epdk, news, occupancy, places, reliability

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


async def _routes(client, origin: dict, dest: dict, avoid: Optional[dict] = None, via: Optional[list] = None) -> list:
    """Ana rota + Google'ın önerdiği alternatifler (en fazla 3). avoid: {"avoidTolls","avoidHighways","avoidFerries"}.
    via: ara duraklar (Google ara durakla alternatif rota vermez, tek rota gelir)."""
    body = {"origin": origin, "destination": dest, "travelMode": "DRIVE", "computeAlternativeRoutes": not via,
            "routingPreference": "TRAFFIC_UNAWARE", "languageCode": "tr", "units": "METRIC"}
    if via:
        body["intermediates"] = via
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
        legs = x.get("legs") or [{}]
        end = (legs[-1].get("endLocation") or {}).get("latLng") or {}
        vias = [((lg.get("endLocation") or {}).get("latLng") or {}) for lg in legs[:-1]]
        out.append({"distanceKm": round(x["distanceMeters"] / 1000, 1),
                    "durationMin": round(int(str(x.get("duration", "0s")).rstrip("s") or 0) / 60),
                    "polyline": x["polyline"]["encodedPolyline"],
                    "end": [end.get("latitude"), end.get("longitude")],
                    "viaPts": [[p.get("latitude"), p.get("longitude")] for p in vias if p.get("latitude") is not None]})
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


async def _with_epdk(stations: list, polyline: str, min_kw: int) -> list:
    """Rotanın 3 km yakınındaki EPDK hızlı şarj sahalarını adaylara ekler (Google'ın bulmadıkları).
    Önce rota çevresindeki ~5 km'lik kareler işaretlenir, sadece o karelerdeki sahalar rotaya izdüşürülür."""
    pts = decode_polyline(polyline)
    cum = _cum(pts)
    cells = set()
    for la, ln in pts[::max(1, len(pts) // 3000)]:
        cells.add((int(la / 0.05), int(ln / 0.05)))
    lats = [p[0] for p in pts]; lngs = [p[1] for p in pts]
    sites = await epdk.sites_in_box(min(lats) - 0.05, max(lats) + 0.05, min(lngs) - 0.05, max(lngs) + 0.05,
                                    min_kw=max(min_kw, 40))
    near = []
    for s in sites:
        c = (int(s["lat"] / 0.05), int(s["lng"] / 0.05))
        if any((c[0] + dx, c[1] + dy) in cells for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
            near.append(s)
    google = [dict(x) for x in stations]
    merged = epdk.merge(google, near)
    known = {x["id"] for x in google}
    out = google
    for s in merged:
        if s["id"] in known:
            continue
        rkm, off = _project(pts, cum, (s["lat"], s["lng"]))
        if off <= 3.0:
            out.append({**s, "distance": 0, "routeKm": round(rkm, 1), "detourKm": round(off, 1)})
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


STOP_OVERHEAD_MIN = 6        # park, bağlanma, ödeme
DETOUR_MIN_PER_KM = 3        # rotadan sapma (gidiş + dönüş, şehir içi hız)
BUSY_PENALTY_MIN = 8         # anlık doluysa bekleme ihtimali


async def _elevation(pts: list, cum: list, ckey: str) -> Optional[list]:
    """Rota boyunca yükseklik profili [(km, metre)] (yaklaşık 3 km'de bir, en fazla 300 nokta). 24 saat önbellek."""
    cached = await cache.get_json(ckey)
    if cached is not None:
        return cached or None
    total = cum[-1]
    step = max(3.0, total / 300.0)
    samples, nxt = [], 0.0
    for p, c in zip(pts, cum):
        if c >= nxt:
            samples.append((c, p[0], p[1]))
            nxt = c + step
    if samples[-1][0] < total:
        samples.append((total, pts[-1][0], pts[-1][1]))
    prof = []
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0)) as client:
            for i in range(0, len(samples), 100):
                chunk = samples[i:i + 100]
                r = await client.get("https://api.open-meteo.com/v1/elevation", params={
                    "latitude": ",".join(f"{x[1]:.5f}" for x in chunk),
                    "longitude": ",".join(f"{x[2]:.5f}" for x in chunk)})
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code}")
                el = r.json().get("elevation") or []
                if len(el) != len(chunk):
                    raise RuntimeError("eksik yükseklik")
                prof += [(round(x[0], 2), float(e)) for x, e in zip(chunk, el)]
    except Exception as e:
        log.warning("Yükseklik verisi alınamadı: %s", e)
        await cache.set_json(ckey, [], 3600)
        return None
    await cache.set_json(ckey, prof, 24 * 3600)
    return prof


def _climb_energy(prof: list, mass_kg: float, kwh_per_pct: float) -> tuple:
    """Yükseklik profilinden km'ye göre birikimli yokuş enerjisi (% batarya) ve toplam çıkış/iniş (m)."""
    g, eff, regen = 9.81, 0.88, 0.65
    kms, cum_pct, up, down, acc = [prof[0][0]], [0.0], 0.0, 0.0, 0.0
    for (k1, h1), (k2, h2) in zip(prof, prof[1:]):
        dh = h2 - h1
        if dh > 0:
            up += dh
            kwh = mass_kg * g * dh / 3.6e6 / eff
        else:
            down += -dh
            kwh = -mass_kg * g * (-dh) / 3.6e6 * regen
        acc += kwh / kwh_per_pct
        kms.append(k2); cum_pct.append(acc)
    return kms, cum_pct, round(up), round(down)


def _interp(xs: list, ys: list, x: float) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    lo, hi = 0, len(xs) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if xs[mid] <= x:
            lo = mid
        else:
            hi = mid
    t = (x - xs[lo]) / max(1e-9, xs[hi] - xs[lo])
    return ys[lo] + t * (ys[hi] - ys[lo])


def _prices() -> tuple:
    """(firma adı -> DC TL/kWh, ortalama DC TL/kWh)"""
    try:
        with open(config.PRICES_FILE, encoding="utf-8") as f:
            ch = json.load(f).get("charging") or {}
    except Exception:
        return {}, None
    ops = {}
    for o in ch.get("operators") or []:
        if o.get("name") and isinstance(o.get("dcTlKwh"), (int, float)):
            ops[o["name"].lower()] = float(o["dcTlKwh"])
    avg = ch.get("dcAvgTlKwh")
    return ops, (float(avg) if isinstance(avg, (int, float)) else None)


def _compatible(s: dict) -> bool:
    return not s.get("connectors") or any(c["type"] in ("CCS2", "Tesla", "NACS") for c in s["connectors"])


def _optimal(v: dict, stations: list, total: float, start_soc: float, reserve: float, final: float,
             cap: float, energy) -> Optional[list]:
    """
    En kısa toplam süreli durak dizisi (etiketli en iyi yol araması). energy(a_km, b_km) -> gereken % batarya.
    Dönüş: [(istasyon, varış %, çıkış %)] ya da yol yoksa None. Durak yoksa [].
    Her durakta iki seçenek denenir: bir sonraki noktaya yetecek kadar ya da üst sınıra kadar şarj
    (bu tür problemlerde en iyi çözüm hep bu iki seçenekten oluşur).
    """
    cand = [s for s in stations if 15 <= s["routeKm"] <= total - 5 and _compatible(s)
            and (s.get("reliability") or {}).get("pct", 100) >= 50]      # sık arızalı istasyon önerilmez
    nodes = [{"routeKm": 0.0}] + cand + [{"routeKm": total}]
    n_end = len(nodes) - 1
    labels = [[] for _ in nodes]          # her düğüm: [(varış %, maliyet dk, önceki düğüm, önceki etiket, önceki çıkış %)]
    labels[0] = [(float(start_soc), 0.0, None, None, None)]

    def stop_cost(j: int, arr: float, dep: float) -> float:
        s = nodes[j]
        busy = BUSY_PENALTY_MIN if (s.get("totalCount") and s.get("availableCount") == 0) else 0
        rel = (s.get("reliability") or {}).get("pct", 100)
        risk = 0 if rel >= 85 else (100 - rel) / 3          # arıza riski: bekleme/başka istasyona gitme payı (dk)
        return (_charge_minutes(v, s["maxKw"], arr, dep) + STOP_OVERHEAD_MIN
                + s.get("detourKm", 0) * DETOUR_MIN_PER_KM + busy + risk)

    for j in range(n_end):
        if not labels[j]:
            continue
        # Pareto budama: daha yüksek varış ve daha düşük maliyet olanı tut, en fazla 25 etiket
        labels[j].sort(key=lambda L: (-L[0], L[1]))
        kept, best_cost = [], float("inf")
        for L in labels[j]:
            if L[1] < best_cost - 1e-6:
                kept.append(L); best_cost = L[1]
        labels[j] = kept[:25]
        kj = nodes[j]["routeKm"]
        for li, (arr, cost, _, _, _) in enumerate(labels[j]):
            top = arr if j == 0 else max(arr, cap)
            for k in range(j + 1, n_end + 1):
                kk = nodes[k]["routeKm"]
                if (kk - kj) > 0 and energy(kj, kk) > top - reserve + 15:
                    break
                e = energy(kj, kk)
                need = (final + 3 + e) if k == n_end else (reserve + e)
                if j == 0:
                    if arr - e >= (final - 0.5 if k == n_end else reserve):
                        labels[k].append((arr - e, cost, j, li, arr))
                    continue
                opts = {round(max(arr, need), 2)}
                if k != n_end and cap > arr:
                    opts.add(round(cap, 2))
                for dep in opts:
                    if dep > max(cap, arr) + 1e-6 or dep - e < (final - 0.5 if k == n_end else reserve):
                        continue
                    if dep <= arr + 0.5:          # şarj etmeden durmak anlamsız
                        continue
                    labels[k].append((dep - e, cost + stop_cost(j, arr, dep), j, li, dep))
    if not labels[n_end]:
        return None
    end = min(labels[n_end], key=lambda L: L[1])
    path, node, L = [], n_end, end
    while L[2] is not None:
        pj, pli, dep = L[2], L[3], L[4]
        prev = labels[pj][pli]
        if pj != 0:
            path.append((nodes[pj], prev[0], dep))
        node, L = pj, prev
    path.reverse()
    return path


async def plan(device: str, origin: dict, dest: dict, vehicle_id: Optional[str], start_soc: int,
               reserve: int = 10, min_kw: int = 50, route_index: int = 0, limit: Optional[int] = None,
               arrive_soc: Optional[int] = None, avoid: Optional[dict] = None, via: Optional[list] = None,
               operators: Optional[list] = None) -> dict:
    """arrive_soc: varışta en az kalması istenen batarya (%). avoid: otoyol / ücretli yol / feribot kullanma.
    via: ara duraklar (Google Routes waypoint biçiminde, en fazla 3). operators: tercih edilen şarj firmaları."""
    cat = {x["id"]: x for x in news._catalog()}
    v = cat.get(vehicle_id or "")
    if not v:
        return {"error": "Önce aracını seç: Ben, Profil, Aracım"}
    if not config.ROUTES_KEY:
        return {"error": "Rota planlayıcı şu an kullanılamıyor"}

    day = time.strftime("%Y%m%d", time.gmtime())
    avoid = {k: bool(v) for k, v in (avoid or {}).items() if v}
    via = (via or [])[:3]
    key_src = json.dumps([origin, dest, min_kw] + ([avoid] if avoid else []) + ([via] if via else []),
                         sort_keys=True, ensure_ascii=False)
    gkey = "rp:" + hashlib.sha256(key_src.encode()).hexdigest()[:32]
    routes = await cache.get_json(gkey)
    if not routes:
        limit = limit or config.ROUTE_DAILY_LIMIT
        if await cache.incr(f"rp:d:{device}:{day}", 90000) > limit:
            extra = "" if limit > config.ROUTE_DAILY_LIMIT else " EVrota Premium ile sınırsız rota planlayabilirsin."
            return {"error": f"Bugünkü rota hakkın doldu ({limit}). Yarın tekrar dene.{extra}"}
        async with httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=5.0)) as client:
            routes = await _routes(client, origin, dest, avoid, via)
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
    if route["distanceKm"] > 60:
        try:
            stations = await _with_epdk(stations, route["polyline"], min_kw)
        except Exception as e:
            log.warning("Rota EPDK istasyonları eklenemedi: %s", e)
    await reliability.attach(stations)          # sık arızalı istasyonlar elenir / cezalandırılır
    winter = _winter()
    # Gerçek hava: başlangıç ve varış noktalarının ortalaması (alınamazsa mevsime göre)
    pts_all = decode_polyline(route["polyline"])
    wx_a = await weather(pts_all[0][0], pts_all[0][1])
    wx_b = await weather(pts_all[-1][0], pts_all[-1][1])
    wxs = [w for w in (wx_a, wx_b) if w]
    temp = sum(w["tempC"] for w in wxs) / len(wxs) if wxs else None
    wind = max(w["windKmh"] for w in wxs) if wxs else None
    factor = range_factor(temp, wind)          # otoyol gerçek menzil / WLTP
    total = route["distanceKm"]
    # Ortalama hız: yüksek hızda tüketim artar, karışık yolda azalır
    avg_kmh = total / max(0.1, route["durationMin"] / 60.0)
    factor *= 1.06 if avg_kmh < 65 else (0.95 if avg_kmh > 100 else 1.0)
    real_range = v["rangeWltp"] * factor
    km_per_pct = real_range / 100.0
    kwh_per_pct = v["batteryKwh"] / 100.0

    # Yokuş/iniş (ücretsiz yükseklik verisi); alınamazsa sadece mesafe
    mass = 1500 + 7 * v["batteryKwh"] + 100            # araç (bataryaya göre yaklaşık) + yolcu
    prof = await _elevation(pts_all, _cum(pts_all), f"{gkey}:el{route_index}") if total > 30 else None
    climb = _climb_energy(prof, mass, kwh_per_pct) if prof and len(prof) > 1 else None

    def energy(a: float, b: float) -> float:
        e = (b - a) / km_per_pct
        if climb:
            e += _interp(climb[0], climb[1], b) - _interp(climb[0], climb[1], a)
        return max(0.0, e) if b - a > 0 else e

    final = max(reserve, arrive_soc or reserve)        # varışta istenen en az batarya
    cap = 90.0 if final > 20 else 80.0
    pos, soc, stops, warnings = 0.0, float(start_soc), [], []
    opt = None
    prefs = {o for o in (operators or []) if isinstance(o, str)}
    if prefs:
        # Tercih edilen firmalarla dene; olmazsa tüm firmalar (uyarıyla)
        try:
            opt = _optimal(v, [s for s in stations if s.get("operator") in prefs], total, float(start_soc),
                           float(reserve), float(final), cap, energy)
        except Exception as e:
            log.warning("Firma tercihli eniyileme hatası: %s", e)
        if opt is None:
            warnings.append("Seçtiğin firmalarla bu rota tamamlanamıyor; diğer firmaların istasyonları da kullanıldı")
    try:
        if opt is None:
            opt = _optimal(v, stations, total, float(start_soc), float(reserve), float(final), cap, energy)
    except Exception as e:
        log.warning("Durak eniyileme hatası: %s", e)
    if opt is not None:
        for st, arr, dep in opt:
            stops.append({
                "id": st["id"], "name": st["name"], "operator": st["operator"], "address": st["address"],
                "lat": st["lat"], "lng": st["lng"], "maxKw": st["maxKw"], "available": st.get("availableCount"),
                "total": st.get("totalCount"), "green": bool(st.get("green")), "reliability": st.get("reliability"), "routeKm": st["routeKm"], "detourKm": st["detourKm"],
                "arriveSoc": round(arr), "departSoc": round(dep), "chargeMin": _charge_minutes(v, st["maxKw"], arr, dep),
                "kwh": round((dep - arr) * kwh_per_pct, 1)})
            pos, soc = st["routeKm"], dep
    for _ in range(0 if opt is not None else 12):
        reach = pos + (soc - reserve) * km_per_pct
        if soc - energy(pos, total) >= final - 0.5:   # küçük yuvarlama farkı yüzünden gereksiz durak olmasın
            break
        window = [s for s in stations if pos + 15 < s["routeKm"] <= reach
                  and (s.get("reliability") or {}).get("pct", 100) >= 50]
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
        arrive = soc - energy(pos, best["routeKm"])
        # Bu duraktan varışa yetecek kadar (+3 pay); yetmiyorsa üst sınıra kadar. Çok kısa (5 dk'lık) duraklar
        # yerine en az %15 doldurulur: ayrı bir durak daha yapmaktansa bir duraklık şarj daha verimli.
        need_to_dest = max(reserve + 5, final) + energy(best["routeKm"], total) + 3
        target = min(cap, max(arrive + 15, need_to_dest))
        mins = _charge_minutes(v, best["maxKw"], arrive, target)
        stops.append({
            "id": best["id"], "name": best["name"], "operator": best["operator"], "address": best["address"],
            "lat": best["lat"], "lng": best["lng"], "maxKw": best["maxKw"], "available": best.get("availableCount"),
            "total": best.get("totalCount"), "green": bool(best.get("green")), "reliability": best.get("reliability"), "routeKm": best["routeKm"], "detourKm": best["detourKm"],
            "arriveSoc": round(arrive), "departSoc": round(target), "chargeMin": mins,
            "kwh": round((target - arrive) * kwh_per_pct, 1)})
        pos, soc = best["routeKm"], target

    arrive_dest = soc - energy(pos, total)
    # Doluluk geçmişi (varsa): durak saatinde genelde ne kadar boş
    for s in stops:
        pat = await occupancy.pattern(s["id"])
        if pat and pat.get("enough"):
            s["usuallyFree"] = pat.get("now")
    op_prices, price = _prices()
    cost_total, priced = 0.0, True
    for s in stops:
        p = op_prices.get((s.get("operator") or "").lower(), price)
        if isinstance(p, (int, float)):
            s["priceTlKwh"] = p
            s["costTl"] = round(s["kwh"] * p)
            cost_total += s["kwh"] * p
        else:
            priced = False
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
        "costTl": round(cost_total) if priced and stops else (0 if not stops else None),
        "stationsFound": len(stations), "warnings": warnings,
        "weather": None if temp is None else {"tempC": round(temp), "windKmh": wind},
        "elevation": {"upM": climb[2], "downM": climb[3]} if climb else None,
        "optimized": opt is not None,
        # Ara duraklar rotadaki yerleriyle (uygulama Google Maps'e şarj duraklarıyla sıralı ekler)
        "via": [{"lat": p[0], "lng": p[1], "routeKm": round(_project(pts_all, _cum(pts_all), (p[0], p[1]))[0], 1)}
                for p in route.get("viaPts") or []],
        "assumptions": (f"Hava {round(temp)}°C" + (f", rüzgâr {wind} km/s" if wind and wind > 30 else "") if temp is not None
                        else ("Kış" if winter else "Yaz")) + f", otoyol, menzil yaklaşık {round(real_range)} km, rezerv %{reserve}"
                       + (f", yokuş {climb[2]} m, iniş {climb[3]} m" if climb else ""),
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
