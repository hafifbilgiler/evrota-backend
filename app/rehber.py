"""
Yol rehberi: Mola Rehberi (şarj süresinde gidip dönülebilecek yerler) ve Varış Rehberi (şehrin yiyecekleri ve gün planı).

Mola: durak başına tek Google Places çağrısı (Nearby Search Pro). Günde en fazla MOLA_DAILY_CAP yeni arama; sınır dolarsa ya da
hata olursa liste boş döner, ekranın "ile gelmişken" bölümü yine dolu olur.
Şehir: elle hazırlanmış dosya YOK. Bir şehre ilk rota çizilince Gemini rehberi yazar, her yer Google Haritalar'da aranır; o ilde
bulunmayan yer atılır. Sonuç mevsim başına bir kez üretilir, sonra herkese önbellekten gider.
Maliyet: yer araması "IDs Only" (ücretsiz, sınırsız), il ve kapalı mı kontrolü Place Details Pro (ayda 5.000 ücretsiz, şehir başına ~15). Gemini'de Google
araması bilerek açılmadı: o sonuçların saklanıp başka kullanıcıya gösterilmesine Google izin vermiyor, her açılışta sormak gerekirdi.
Premium kilidi burada: ücretsiz kullanıcıya kilitli yerin adı ve gün planı hiç gönderilmez.

Deneme:  python -m app.rehber Antalya Bodrum     (--yenile: önbelleği atla)
"""
import asyncio
import json
import logging
import math
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from . import cache, config, db, iller, places, trip_cost

log = logging.getLogger("evrota.rehber")
TR = timezone(timedelta(hours=3))

# ── Mola ───────────────────────────────────────────────────────
RADIUS = 800.0
MAX_ITEMS = 5
KEEP_MIN = {"yemek": 15, "kahve": 8, "gez": 8, "cocuk": 8}         # dönüş hesaplanınca o yerde kalması gereken en az süre
SEARCH_TYPES = ["restaurant", "cafe", "coffee_shop", "bakery", "museum", "tourist_attraction", "historical_landmark", "park", "playground"]
_KIND = {
    "cocuk": {"playground", "amusement_center", "amusement_park", "children_store", "zoo", "aquarium"},
    "kahve": {"cafe", "coffee_shop", "bakery", "tea_house", "ice_cream_shop", "dessert_shop", "dessert_restaurant", "confectionery",
              "pastry_shop", "cake_shop", "donut_shop", "chocolate_shop", "juice_shop", "coffee_stand"},
    "gez": {"museum", "tourist_attraction", "historical_landmark", "historical_place", "park", "monument", "art_gallery", "garden",
            "botanical_garden", "city_park", "national_park", "observation_deck", "plaza", "mosque", "castle", "market"},
}
_FOOD = {"meal_takeaway", "food_court", "diner", "kebab_shop", "steak_house", "cafeteria", "bistro", "bar_and_grill", "sandwich_shop", "deli"}
_LABEL = {"yemek": "Lokanta", "kahve": "Kafe", "gez": "Gezilecek yer", "cocuk": "Çocuklara uygun"}


def kind_of(primary: Optional[str], types: list) -> Optional[str]:
    """Yerin sekmesi. Önce asıl tür; otel, market, akaryakıt gibi başka asıl türü olan yer önerilmez."""
    for t in [primary] if primary else types or []:
        for k, s in _KIND.items():
            if t in s:
                return k
        if t == "restaurant" or t.endswith("_restaurant") or t in _FOOD:
            return "yemek"
    return None


def walk_min(meters: float) -> int:
    """Kuş uçuşu mesafe x 1,3, dakikada 75 m, yukarı yuvarlanır."""
    return max(1, math.ceil(meters * 1.3 / 75))


def fits(kind: str, dk: int, walk: int) -> Optional[int]:
    """Gidiş dönüş düşülünce kalan süre; yetmiyorsa None."""
    left = dk - 2 * walk
    return left if left >= KEEP_MIN[kind] else None


def split(found: list, dk: int, premium: bool) -> tuple:
    """(yerler, kilitli). Ücretsizde her sekmenin ilk önerisi açık, kalanların yalnızca yürüme dakikası."""
    out, locked = {k: [] for k in KEEP_MIN}, {k: [] for k in KEEP_MIN}
    for p in found:
        left = fits(p["k"], dk, p["yuruDk"])
        if left is not None and len(out[p["k"]]) < MAX_ITEMS:
            out[p["k"]].append({**{x: p[x] for x in ("ad", "tur", "yuruDk", "lat", "lng", "harita")}, "kalanDk": left})
    if not premium:
        for k, v in out.items():
            locked[k] = [p["yuruDk"] for p in v[1:]]
            out[k] = v[:1]
    return out, locked


async def _search(lat: float, lng: float) -> Optional[list]:
    """Duraktaki yerler, Google'ın popülerlik sırasıyla. None: bakılamadı (sınır doldu, hata)."""
    if not config.GOOGLE_PLACES_API_KEY:
        return None
    ck = f"mola:{round(lat, 4)}:{round(lng, 4)}"
    hit = await cache.get_json(ck)
    if hit is not None:
        return hit
    if await cache.get_json(ck + ":x"):          # az önce hata verdi; uygulama 4 saniyede bir sorarken günlük hak bitmesin
        return None
    if await cache.incr(f"molacap:{time.strftime('%Y%m%d', time.gmtime())}", 180000) > config.MOLA_DAILY_CAP:
        return None
    body = {"includedTypes": SEARCH_TYPES, "maxResultCount": 20, "rankPreference": "POPULARITY", "languageCode": "tr", "regionCode": "TR",
            "locationRestriction": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": RADIUS}}}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0)) as client:
            r = await client.post("https://places.googleapis.com/v1/places:searchNearby", json=body,
                                  headers={"X-Goog-Api-Key": config.GOOGLE_PLACES_API_KEY,
                                           "X-Goog-FieldMask": "places.displayName,places.location,places.primaryType,places.types,"
                                                               "places.primaryTypeDisplayName,places.googleMapsUri,places.businessStatus"})
        if r.status_code != 200:
            log.warning("Mola araması HTTP %s: %s", r.status_code, r.text[:200])
            await cache.set_json(ck + ":x", 1, 45)
            return None
        out, seen = [], set()
        for p in r.json().get("places") or []:
            name, loc = (p.get("displayName") or {}).get("text"), p.get("location") or {}
            k = kind_of(p.get("primaryType"), p.get("types") or [])
            if str(p.get("businessStatus") or "").startswith("CLOSED"):          # kapanmış ya da geçici kapalı
                continue
            if not name or not k or loc.get("latitude") is None or name.lower() in seen:
                continue
            seen.add(name.lower())
            out.append({"k": k, "ad": name[:80], "tur": (p.get("primaryTypeDisplayName") or {}).get("text") or _LABEL[k],
                        "yuruDk": walk_min(places.distance_m(lat, lng, loc["latitude"], loc["longitude"])),
                        "lat": loc["latitude"], "lng": loc["longitude"], "harita": p.get("googleMapsUri") or ""})
    except Exception as e:
        log.warning("Mola araması hatası: %s", e)
        await cache.set_json(ck + ":x", 1, 45)
        return None
    await cache.set_json(ck, out, config.MOLA_TTL)
    return out


async def mola(lat: float, lng: float, il: Optional[str], dk: int, premium: bool) -> dict:
    il = iller.canonical(il) or iller.at(lat, lng)
    found, c = await asyncio.gather(_search(lat, lng), rehber(il, 2.0))      # yakındaki yerler şehir rehberini beklemesin
    yerler, kilitli = split(found or [], dk, premium)
    return {"dk": dk, "il": il, "meshur": (c or {}).get("lezzet") or [], "ildeGez": [_seen(x) for x in (c or {}).get("gez") or []],
            "yerler": yerler, "kilitli": kilitli, "premium": premium,
            "bakildi": found is not None,          # false: aranamadı, uygulama "yer bulamadık" demesin
            "hazirlaniyor": bool(il and c is None and running(il))}


# ── Şehir ──────────────────────────────────────────────────────
SCENES = ("deniz", "gol", "dag", "orman", "bozkir", "peribacasi", "tarihi", "buyuksehir")
FOODS = ("corba", "et", "hamur", "tatli", "balik", "sebze", "icecek", "peynir")
PLANS = ("cocuklu", "iki", "doga")
# Kendi rehberi olan tatil yerleri: ili, merkezi, bu merkeze kaç km yakınsa onun rehberi açılır
TATIL = {
    "Bodrum": ("Muğla", 37.034, 27.430, 22), "Fethiye": ("Muğla", 36.622, 29.116, 20), "Marmaris": ("Muğla", 36.855, 28.271, 15),
    "Datça": ("Muğla", 36.727, 27.687, 25), "Alanya": ("Antalya", 36.544, 31.999, 20), "Kaş": ("Antalya", 36.200, 29.641, 15),
    "Kemer": ("Antalya", 36.602, 30.560, 15), "Side": ("Antalya", 36.767, 31.389, 10), "Çeşme": ("İzmir", 38.324, 26.303, 15),
    "Kuşadası": ("Aydın", 37.858, 27.261, 12), "Ayvalık": ("Balıkesir", 39.319, 26.693, 12), "Didim": ("Aydın", 37.375, 27.268, 15),
    "Bozcaada": ("Çanakkale", 39.835, 26.070, 8), "Assos": ("Çanakkale", 39.491, 26.337, 10), "Amasra": ("Bartın", 41.747, 32.386, 8),
    "Şile": ("İstanbul", 41.176, 29.611, 12), "Ağva": ("İstanbul", 41.137, 29.857, 8), "Abant": ("Bolu", 40.606, 31.279, 8),
    "Safranbolu": ("Karabük", 41.246, 32.693, 6), "Ürgüp": ("Nevşehir", 38.631, 34.912, 5), "Göreme": ("Nevşehir", 38.643, 34.829, 4),
    "Uludağ": ("Bursa", 40.107, 29.130, 8),
}
MAX_KM = 45                       # bir günün yerleri birbirine en fazla bu kadar uzak
KEEP_DAYS = 90                    # kapanan yer rehberde uzun süre kalmasın
SURUM = 2                         # kurallar değişince artır: eski rehberler kullanılmaz, yeniden yazılır
# Kapalı olduğu haberlerden bilinen yerler (norm ile yazılır); açılınca sil
KAPALI = {"antalya muzesi", "antalya arkeoloji muzesi"}          # 2025'te yıkıldı, yenisi yapılıyor
WAIT = 12.0                       # uygulama en fazla bu kadar bekler; bitmezse "hazirlaniyor" döner, arama arkada sürer
_running: dict = {}
_BAD = re.compile(r"[→·≈*]|₺|\bTL\b|\bücretsiz\b|\bbedava\b|\d{1,2}[:.]\d{2}", re.I)
_BUSINESS = {"lodging", "hotel", "store", "real_estate_agency", "travel_agency", "restaurant", "cafe", "bar", "school"}
_SIGHT = {"tourist_attraction", "museum", "park", "historical_landmark", "historical_place", "place_of_worship", "mosque", "natural_feature",
          "national_park", "zoo", "aquarium", "amusement_park", "beach", "garden", "market"}

PROMPT = """Bir elektrikli araç uygulamasının "Varış Rehberi" ekranını yazıyorsun. Kullanıcı arabasıyla {yer} şehrine varıyor.
Mevsim: {mevsim}. Dil: sıcak, eğlenceli, kısa Türkçe; bir arkadaşın önerir gibi. Okuyana "sen" de:
"gez", "izle", "gör", "dene". "Gezin", "izleyin", "görün" yazma. Reklam dili yok, emoji yok.

Yaz:
- sahne: şehri en iyi anlatan manzara, şunlardan biri: {sahneler}
- lezzet: {yer} ile özdeşleşmiş, orada kolay bulunan 4 yiyecek ya da içecek, en ünlüsü başta. tur şunlardan biri: {turler}
- gez: {yer} içinde mutlaka görülecek 5 yer
- plan: üç ayrı gün. cocuklu (çocuklu aile), iki (iki kişilik, manzaralı ve sakin), doga (doğa). Her günde sabahtan akşama 5 yer.
  saat "10:00" biçiminde ve sırayla artar. Bir günün yerleri birbirine en fazla 30 km olsun, yolda dolanmasın.

Kurallar:
- Yalnızca gerçekten var olduğundan emin olduğun, {il} ili sınırları içindeki yerler. Haritada aranınca bulunacak bilinen adını yaz.
- Restoran, kafe, otel, mağaza, etkinlik adı verme. Kalıcı yerler: müze, kale, park, şelale, sahil, tarihi çarşı, köy.
- Yıkılmış, kapatılmış, restorasyonda ya da yeniden yapılmakta olan yeri yazma. Açık olduğundan emin değilsen başka yer seç.
- not: tek cümle, en fazla 80 karakter; o yere özel somut bir şey söylesin (ne görürsün, neden güzel). Tarih, rakam ve efsane uydurma.
- Fiyat, açılış saati, "ücretsiz" yazma. {mevsimkural}
JSON: {{"sahne":"","lezzet":[{{"ad":"","not":"","tur":""}}],"gez":[{{"ad":"","not":""}}],
"plan":{{"cocuklu":[{{"saat":"10:00","ad":"","not":""}}],"iki":[],"doga":[]}}}}"""

CHECK = """Aşağıdaki liste {yer} ({il}) için yazılmış bir şehir rehberinden. Türkiye'yi iyi bilen titiz bir editör gibi oku.
Şu maddelerin adını "yanlis" listesine yaz: {yer} ile ilgisi olmayan ya da başka şehrin ünlü yemeği; o ilde olmayan yer; yıkılmış, kapalı ya da restorasyondaki yer; notu
yanlış ya da emin olamadığın bilgi içeren madde. Doğru olanları yazma. JSON: {{"yanlis":["ad"]}}

{liste}"""


def _seen(x: dict) -> dict:
    return {"ad": x["ad"], "not": x["not"]}


def season(month: Optional[int] = None) -> str:
    return "kis" if (month or datetime.now(TR).month) in (11, 12, 1, 2, 3) else "yaz"


def _key(name: str, mevsim: str) -> str:
    return f"sehir{SURUM}:{name}:{mevsim}"


def guide_name(il: Optional[str], lat: Optional[float] = None, lng: Optional[float] = None) -> Optional[str]:
    """Varış için açılacak rehber: tatil yerine yakınsa orası, değilse il."""
    if lat is not None and lng is not None:
        near = [(places.distance_m(lat, lng, a, b) / 1000, n) for n, (i, a, b, km) in TATIL.items()
                if i == il and places.distance_m(lat, lng, a, b) <= km * 1000]
        if near:
            return min(near)[1]
    return iller.canonical(il)


async def _ask(prompt: str, tokens: int) -> Optional[dict]:
    m = config.GUIDE_GEMINI_MODEL
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0)) as client:
        cand = await trip_cost._generate(client, m, {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                                                     "generationConfig": config.gemini_config(m, 0.5, tokens, json_mode=True)})
    return trip_cost._extract(trip_cost._text(cand or {}))


async def _find(client, name: str, yer: str, il: str) -> Optional[dict]:
    """Yer haritada var mı ve gerçekten bu ilde mi. {"id", "lat", "lng"} ya da None. Koordinat rehbere yazılmaz (bkz. _coords)."""
    pts = [p for ring in iller.polys()[il] for p in ring]
    lats, lngs = [p[0] for p in pts], [p[1] for p in pts]
    key = {"X-Goog-Api-Key": config.GOOGLE_PLACES_API_KEY}
    r = await client.post("https://places.googleapis.com/v1/places:searchText", headers={**key, "X-Goog-FieldMask": "places.id"},
                          json={"textQuery": f"{name}, {yer if yer == il else f'{yer}, {il}'}", "languageCode": "tr", "regionCode": "TR",
                                "pageSize": 1, "locationRestriction": {"rectangle": {
                                    "low": {"latitude": min(lats), "longitude": min(lngs)},
                                    "high": {"latitude": max(lats), "longitude": max(lngs)}}}})
    if r.status_code != 200:
        raise RuntimeError(f"Yer araması HTTP {r.status_code}: {r.text[:200]}")
    pid = ((r.json().get("places") or [{}])[0]).get("id")
    if not pid:
        return None
    r = await client.get(f"https://places.googleapis.com/v1/places/{pid}", headers={**key, "X-Goog-FieldMask": "location,types,businessStatus"})
    if r.status_code != 200:
        raise RuntimeError(f"Yer kontrolü HTTP {r.status_code}: {r.text[:200]}")
    d = r.json()
    loc, types = d.get("location") or {}, set(d.get("types") or [])
    if str(d.get("businessStatus") or "").startswith("CLOSED"):          # yıkılmış, kapanmış ya da geçici kapalı
        return None
    if loc.get("latitude") is None or iller.distance_km(il, loc["latitude"], loc["longitude"]) > 5:
        return None
    if types & {"administrative_area_level_1", "country"}:          # bulamayınca ilin kendisini döndürmüş
        return None
    if types & _BUSINESS and not types & _SIGHT:          # aranan yer yok, adı benzeyen işletme gelmiş
        return None
    return {"id": pid, "lat": loc["latitude"], "lng": loc["longitude"]}


def _ok(x, wrong: set) -> bool:
    return (isinstance(x, dict) and isinstance(x.get("ad"), str) and isinstance(x.get("not"), str) and 1 < len(x["ad"].strip()) <= 60
            and 5 < len(x["not"].strip()) <= 110 and not _BAD.search(x["ad"] + " " + x["not"]) and iller.norm(x["ad"]) not in wrong | KAPALI)


def _day(rows: list, found: dict) -> list:
    """Günün ilk üç geçerli yeri: haritada var, saati sırada, öncekilere yakın."""
    out, last = [], ""
    for x in rows:
        p, h = found.get(iller.norm(x["ad"])), str(x.get("saat") or "")
        if not p or not re.fullmatch(r"(0[89]|1\d|2[01]):[0-5]\d", h) or h <= last or p["id"] in {o["placeId"] for o, _ in out}:
            continue
        if any(places.distance_m(p["lat"], p["lng"], q["lat"], q["lng"]) > MAX_KM * 1000 for _, q in out):
            continue
        out.append(({"saat": h, "ad": x["ad"].strip(), "not": x["not"].strip(), "placeId": p["id"]}, p))
        last = h
        if len(out) == 3:
            break
    return [o for o, _ in out] if len(out) == 3 else []


def build(d: dict, wrong: set, found: dict) -> Optional[dict]:
    """Gemini'nin yazdığından yalnızca doğrulananları alır. 3 yiyecek, 3 yer ve en az bir gün planı çıkmazsa None."""
    foods = [{"ad": x["ad"].strip(), "not": x["not"].strip(), "tur": x["tur"]} for x in d.get("lezzet") or []
             if _ok(x, wrong) and x.get("tur") in FOODS][:3]
    gez = [{"ad": x["ad"].strip(), "not": x["not"].strip(), "placeId": found[iller.norm(x["ad"])]["id"]} for x in d.get("gez") or []
           if _ok(x, wrong) and found.get(iller.norm(x["ad"]))][:3]
    plan = d.get("plan") if isinstance(d.get("plan"), dict) else {}
    days = {k: _day([x for x in plan.get(k) or [] if _ok(x, wrong)], found) for k in PLANS}
    days = {k: v for k, v in days.items() if v}                 # doğrulanamayan günün sekmesi uygulamada çıkmaz
    if len(foods) < 3 or len(gez) < 3 or not days:
        return None
    return {"sahne": d.get("sahne") if d.get("sahne") in SCENES else "tarihi", "lezzet": foods, "gez": gez, "plan": days}


async def _make(name: str, mevsim: str) -> Optional[dict]:
    il = TATIL[name][0] if name in TATIL else name
    t = time.time()
    d = await _ask(PROMPT.format(
        yer=name, il=il, mevsim="kış" if mevsim == "kis" else "yaz", sahneler=", ".join(SCENES), turler=", ".join(FOODS),
        mevsimkural="Kış: denize girme, plaj, piknik önerme; kapalı yerlere de yer ver." if mevsim == "kis"
        else "Yaz: öğle sıcağına kapalı ya da gölgeli yer koy."), 6000)
    if not d:
        return None
    plan = d.get("plan") if isinstance(d.get("plan"), dict) else {}
    sights = [x for x in list(d.get("gez") or []) + [y for k in PLANS for y in plan.get(k) or []] if _ok(x, set())]
    items = [f"- yiyecek: {x['ad']}: {x['not']}" for x in d.get("lezzet") or [] if _ok(x, set())] + \
            [f"- yer: {x['ad']}: {x['not']}" for x in sights]
    names = {iller.norm(x["ad"]): x["ad"] for x in sights}
    sem = asyncio.Semaphore(6)

    async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0)) as client:
        async def one(n: str):
            async with sem:
                return await _find(client, n, name, il)
        res = await asyncio.gather(_ask(CHECK.format(yer=name, il=il, liste="\n".join(items)), 1500), *(one(n) for n in names.values()))
    if res[0] is None:                    # ikinci okuma yapılamadıysa yayına verme
        return None
    wrong = {iller.norm(str(n)) for n in res[0].get("yanlis") or []}
    out = build(d, wrong, dict(zip(names, res[1:])))
    log.info("Şehir rehberi %s (%s): %s, %.0f sn, elenen: %s, haritada yok: %s", name, mevsim, "hazır" if out else "yetersiz",
             time.time() - t, sorted(wrong), [n for k, n in names.items() if not dict(zip(names, res[1:]))[k]])
    return out


async def _create(name: str, mevsim: str) -> Optional[dict]:
    r, ck, held = cache.client(), _key(name, mevsim), False
    try:
        # Birden çok sunucu kopyası aynı şehri aynı anda üretmesin; başarısız denemeden sonra da kısa süre beklenir
        if not await r.set(f"sehir:lock:{name}:{mevsim}", "1", nx=True, ex=900):
            for _ in range(20):
                await asyncio.sleep(3)
                hit = await cache.get_json(ck)
                if hit:
                    return hit
            return None
        held = True
        if await cache.incr(f"sehircap:{time.strftime('%Y%m%d', time.gmtime())}", 90000) > config.GUIDE_DAILY_CAP:
            return None
        out = await _make(name, mevsim)
        if out:
            if db.ready():
                await db.put_guide(name, f"{mevsim}{SURUM}", out)      # Redis yeniden başlayınca silinir, asıl kayıt veritabanında
            await cache.set_json(ck, out, 86400)
        return out
    except Exception as e:
        log.warning("Şehir rehberi üretilemedi (%s): %s", name, e)
        return None
    finally:
        if held:
            await r.expire(f"sehir:lock:{name}:{mevsim}", 60)      # olmadıysa bir dakika sonra yeniden denenebilir


def running(name: str) -> bool:
    return (name, season()) in _running


async def cached(name: Optional[str]) -> Optional[dict]:
    if not name:
        return None
    ck = _key(name, season())
    hit = await cache.get_json(ck)
    if hit is None and db.ready():
        try:
            hit = await db.get_guide(name, f"{season()}{SURUM}", KEEP_DAYS)
        except Exception as e:
            log.warning("Şehir rehberi okunamadı: %s", e)
        if hit:
            await cache.set_json(ck, hit, 86400)
    return hit


def prepare(name: Optional[str]) -> Optional[asyncio.Task]:
    """Rehberi arka planda hazırlatır (rota çizilince çağrılır ki ekran açıldığında hazır olsun)."""
    if not (name and config.GEMINI_API_KEY and config.GOOGLE_PLACES_API_KEY and cache.client()):
        return None
    key = (name, season())
    if key not in _running:
        _running[key] = asyncio.create_task(_create(*key))
        _running[key].add_done_callback(lambda _: _running.pop(key, None))
    return _running[key]


async def rehber(name: Optional[str], wait: float = WAIT) -> Optional[dict]:
    hit = await cached(name)
    if hit:
        return hit
    task = prepare(name)
    if task is None:
        return None
    try:
        return await asyncio.wait_for(asyncio.shield(task), wait)
    except asyncio.TimeoutError:
        return None


async def _coords(ids: list) -> dict:
    """Yerlerin konumu, araç ekranındaki harita için. Google koordinatın en çok 30 gün saklanmasına izin veriyor: 29 gün Redis'te durur,
    sonra yalnızca konum yeniden sorulur (en ucuz alan). Bulunamayan yer cevapta konumsuz gider."""
    async def one(client, pid: str):
        ck = f"yerkon:{pid}"
        hit = await cache.get_json(ck)
        if hit is not None:
            return pid, hit
        try:
            r = await client.get(f"https://places.googleapis.com/v1/places/{pid}",
                                 headers={"X-Goog-Api-Key": config.GOOGLE_PLACES_API_KEY, "X-Goog-FieldMask": "location"})
            loc = (r.json().get("location") or {}) if r.status_code == 200 else {}
        except Exception as e:
            log.warning("Yer konumu hatası: %s", e)
            loc = {}
        if loc.get("latitude") is None:
            await cache.set_json(ck, [], 3600)
            return pid, []
        pt = [loc["latitude"], loc["longitude"]]
        await cache.set_json(ck, pt, 29 * 86400)
        return pid, pt
    ids = list(dict.fromkeys(i for i in ids if i))[:15]
    if not ids or not config.GOOGLE_PLACES_API_KEY:
        return {}
    async with httpx.AsyncClient(timeout=6.0) as client:
        return {k: v for k, v in await asyncio.gather(*(one(client, i) for i in ids)) if v}


async def sehir(name: str, premium: bool) -> Optional[dict]:
    """None: böyle bir yer yok. {"durum": "hazir" | "hazirlaniyor" | "yok", ...}"""
    key = name if name in TATIL else iller.canonical(name)
    if not key:
        return None
    base = {"ad": key, "il": TATIL[key][0] if key in TATIL else key, "mevsim": season(), "premium": premium}
    c = await rehber(key)
    if not c:
        return {**base, "durum": "hazirlaniyor" if running(key) else "yok"}
    plan = c["plan"] if premium else {}
    where = await _coords([x.get("placeId") for x in list(c["gez"]) + [y for v in plan.values() for y in v]])

    def at(x: dict) -> dict:
        pt = where.get(x.get("placeId"))
        return {**x, "lat": pt[0], "lng": pt[1]} if pt else x
    out = {**base, "durum": "hazir", "sahne": c["sahne"], "lezzet": c["lezzet"], "gez": [at(x) for x in c["gez"]]}
    if premium:
        out["plan"] = {k: [at(x) for x in v] for k, v in plan.items()}
    else:
        out["planKilitli"] = True
        out["planlar"] = list(c["plan"])          # yalnızca hangi günlerin olduğu; yer adları gönderilmez
    return out


async def _main(names: list, fresh: bool) -> int:
    await cache.connect()
    await db.connect()
    if cache.client() is None:
        print("Redis yok")
        return 1
    bad = 0
    for n in names:
        if fresh:
            await cache.client().delete(_key(n, season()), f"sehir:lock:{n}:{season()}")
        c = await (_create(n, season()) if fresh else rehber(n, 180))
        bad += not c
        print(json.dumps({n: c}, ensure_ascii=False, indent=1))
    await cache.close()
    await db.close()
    return 1 if bad else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sys.exit(asyncio.run(_main([a for a in sys.argv[1:] if a[:2] != "--"] or ["Antalya"], "--yenile" in sys.argv)))
