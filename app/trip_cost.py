"""
Yol masrafı: aynı yolu elektrikli, benzinli, dizel ve uçakla karşılaştırır.

Güncel fiyatlar Gemini + Google Search ile gelir, ama kullanıcı başına değil sunucuda toplu alınır:
  - Akaryakıt (benzin, motorin): günde bir kez.  - Köprü ücretleri: haftada bir kez.
  - Uçak bileti: şehir çifti ilk sorulduğunda, sonra FLIGHT_TTL boyunca herkese önbellekten; günlük üst sınır var.
Aramanın getirdiği rakam doğrudan kullanılmaz:
  1) Gemini gerçekten arama yapmış olmalı; arama yazısında geçmeyen rakam silinir.
  2) Birbirini tutan en az iki ayrı site gerekir; eski fiyat gösteren site azınlıkta kalıp elenir.
  3) Kayıtlı fiyattan JUMP kadar saparsa hemen yazılmaz; sonraki sorguda da aynı çıkarsa kabul edilir, Slack'e haber verilir.
  Şüphede kalınırsa son doğru fiyat tarihiyle birlikte kalır. Hiç fiyat yoksa alan null döner, uygulama satırı göstermez.

Sınama (ana sunucuda):  kubectl -n evrota exec deploy/evrota-api -- python -m app.trip_cost
"""
import asyncio
import json
import logging
import math
import re
import statistics
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import httpx

from . import cache, config, slack

log = logging.getLogger("evrota.tripcost")
TR = timezone(timedelta(hours=3))

SAME = 0.015          # bu oranda yakın fiyatlar "aynı" sayılır
JUMP = 0.10           # kayıtlı fiyattan sapma sınırı
KEEP = 60 * 86400     # son doğru fiyat bu kadar saklanır

# Karşılaştırmada kullanılan otoyol tüketimi (L/100 km): aracın gövdesine denk benzinli / dizel. Uygulamada değiştirilebilir.
_CONSUMPTION = {"suv": (8.0, 6.3), "crossover": (7.5, 6.0), "station": (7.2, 5.7), "pickup": (11.0, 8.8),
                "hatchback": (6.4, 5.0), "sedan": (7.0, 5.5)}

# Ücreti yüksek, konumdan kesin tanınan geçişler. Otoyol ve Boğaz geçişleri dahil değildir (uygulamada yazar).
# tl: canlı ücret gelene kadar kullanılan otomobil tarifesi (Temmuz 2026).
BRIDGES = {
    "osmangazi": {"ad": "Osmangazi Köprüsü", "lat": 40.7539, "lng": 29.5147, "tl": 1170},
    "canakkale": {"ad": "1915 Çanakkale Köprüsü", "lat": 40.3394, "lng": 26.6358, "tl": 1170},
}

# windows: oylamaya giren kaynaklar en yeni kaynaktan en fazla bu kadar gün eski olabilir (sırayla denenir).
# max_age: bundan eski tarihli fiyat hiç kabul edilmez (arama geçen yılın haberini getirebilir).
GROUPS = {
    "yakit": {
        "every": 86400, "windows": (3,), "max_age": 10,
        "fields": {"benzin": (20, 500), "motorin": (20, 500)},
        "ask": "İstanbul Avrupa Yakası'nda bugün geçerli 95 oktan benzin ve motorin (dizel) pompa litre satış fiyatı kaç TL? "
               "Son zam veya indirimden sonraki fiyatı ara; en az 3 farklı siteye bak.",
    },
    "kopru": {
        "every": 7 * 86400, "windows": (45, 200), "max_age": 250,
        "fields": {"osmangazi": (300, 20000), "canakkale": (300, 20000)},
        "ask": "Otomobil (1. sınıf araç) için bugün geçerli tek yön geçiş ücretleri kaç TL: Osmangazi Köprüsü ve "
               "1915 Çanakkale Köprüsü? Son zamdan sonraki tarifeyi ara; en az 3 farklı siteye bak.",
    },
}

# Şehir: (enlem, boylam) havalimanı konumu
AIRPORTS = {
    "İstanbul": (41.05, 28.98), "Ankara": (40.128, 32.995), "İzmir": (38.292, 27.157), "Antalya": (36.899, 30.800),
    "Adana": (36.982, 35.280), "Bodrum": (37.251, 27.664), "Dalaman": (36.713, 28.793), "Trabzon": (40.995, 39.790),
    "Gaziantep": (36.947, 37.479), "Kayseri": (38.770, 35.495), "Konya": (37.979, 32.562), "Samsun": (41.255, 36.567),
    "Diyarbakır": (37.894, 40.201), "Van": (38.468, 43.332), "Erzurum": (39.957, 41.170), "Malatya": (38.435, 38.091),
    "Elazığ": (38.607, 39.291), "Hatay": (36.363, 36.282), "Şanlıurfa": (37.446, 38.896), "Mardin": (37.223, 40.632),
    "Sivas": (39.814, 36.904), "Kars": (40.562, 43.115), "Ordu Giresun": (40.966, 38.081), "Rize": (41.170, 40.840),
    "Nevşehir": (38.772, 34.535), "Denizli": (37.786, 29.701), "Batman": (37.929, 41.117), "Erzincan": (39.710, 39.527),
    "Ağrı": (39.655, 43.026), "Iğdır": (39.975, 43.877), "Muş": (38.748, 41.661), "Şırnak": (37.365, 42.058),
    "Kahramanmaraş": (37.539, 36.954), "Adıyaman": (37.731, 38.469), "Tokat": (40.312, 36.372), "Amasya": (40.829, 35.522),
    "Isparta": (37.855, 30.368), "Balıkesir": (39.554, 27.014), "Çanakkale": (40.138, 26.427), "Eskişehir": (39.784, 30.582),
}


def _km(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


# ── Gemini araması ─────────────────────────────────────────────
def _num(v) -> Optional[float]:
    """77.4 · "77,40" · "1.170 TL" · "₺1.483,50" → sayı"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d.,]", "", str(v))
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def _extract(text: str) -> Optional[dict]:
    """Cevaptaki JSON nesnesi (kod bloğu ya da çevresinde yazı olsa da)."""
    i = text.find("{")
    while i >= 0:
        try:
            d, _ = json.JSONDecoder().raw_decode(text[i:])
            if isinstance(d, dict):
                return d
        except ValueError:
            pass
        i = text.find("{", i + 1)
    return None


async def _generate(client, model: str, body: dict) -> Optional[dict]:
    r = await client.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                          headers={"x-goog-api-key": config.GEMINI_API_KEY}, json=body)
    if r.status_code != 200:
        log.warning("Fiyat araması HTTP %s (%s): %s", r.status_code, model, r.text[:200])
        return None
    return (r.json().get("candidates") or [{}])[0]


def _text(cand: dict) -> str:
    return "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or [] if not p.get("thought")).strip()


def _searched(cand: dict) -> bool:
    """Google araması gerçekten yapıldı mı (kaynak listesi ya da dolu arama sorgusu)."""
    m = cand.get("groundingMetadata") or {}
    return bool(m.get("groundingChunks")) or any(str(q).strip() for q in m.get("webSearchQueries") or [])


def _only_seen(v, seen: set):
    """Arama yazısında geçmeyen rakamları siler (biçime çevirirken eklenmiş olabilir)."""
    if isinstance(v, dict):
        return {k: v[k] if k in ("site", "tarih") else _only_seen(v[k], seen) for k in v}
    if isinstance(v, list):
        return [_only_seen(x, seen) for x in v]
    return v if isinstance(v, bool) or _num(v) in seen else None


async def _ask(question: str, shape: str) -> Optional[dict]:
    """
    İki adım: (1) Google aramasıyla düz yazı cevap, (2) aramasız çağrıyla yazının JSON'a çevrilmesi.
    Tek adımda JSON istenince Gemini aramayı ya da kaynak listesini sessizce bırakabiliyor.
    Arama yapılmadan (hafızadan) verilen cevap kabul edilmez; sırayla daha çok düşünme ve ikinci model denenir.
    """
    if not config.GEMINI_API_KEY:
        return None
    today = datetime.now(TR).strftime("%d.%m.%Y")
    system = (f"Bugün {today}. Bu soruyu hafızandan cevaplayamazsın, fiyatlar her gün değişiyor: mutlaka Google'da ara. Sadece bulduğun "
              "sayfalarda yazan rakamları ver, tahmin etme, ortalama alma. Her site için ayrı bir madde yaz: sitenin adresi, fiyatın "
              "geçerli olduğu ya da haberin yayımlandığı tarih (sayfada yoksa 'tarih yok'), sonra rakamlar. Bulamadığını 'yok' yaz.")
    tries = [(config.PRICE_GEMINI_MODEL, "low"), (config.PRICE_GEMINI_MODEL, "medium")]
    if config.AGENT_GEMINI_MODEL != config.PRICE_GEMINI_MODEL:
        tries.append((config.AGENT_GEMINI_MODEL, "low"))
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0)) as client:
            text = ""
            for model, think in tries:
                gen = config.gemini_config(model, 0.2, 4000)
                if "thinkingLevel" in gen["thinkingConfig"]:
                    gen["thinkingConfig"] = {"thinkingLevel": think}
                cand = await _generate(client, model, {
                    "systemInstruction": {"parts": [{"text": system}]},
                    "contents": [{"role": "user", "parts": [{"text": question}]}],
                    "tools": [{"google_search": {}}], "generationConfig": gen})
                if cand and _searched(cand) and _text(cand):
                    text = _text(cand)
                    break
                if cand is not None:
                    log.warning("Fiyat araması kabul edilmedi (%s, %s): bitiş %s, kaynak bilgisi %s, yazı: %s", model, think,
                                cand.get("finishReason"), sorted((cand.get("groundingMetadata") or {}).keys()), _text(cand)[:160])
            if not text:
                return None
            log.info("Arama cevabı: %s", text[:600])
            cand = await _generate(client, config.PRICE_GEMINI_MODEL, {
                "systemInstruction": {"parts": [{"text":
                    f"Bugün {today}. Verilen yazıdaki bilgileri aynen şu JSON biçimine çevir, yazıda olmayan hiçbir şey ekleme, bulunmayan "
                    "alana null yaz. Her site ayrı satır. tarih YYYY-AA-GG olsun. Rakamlar ondalık noktalı sayı olsun: " + shape}]},
                "contents": [{"role": "user", "parts": [{"text": text[:6000]}]}],
                "generationConfig": config.gemini_config(config.PRICE_GEMINI_MODEL, 0.0, 3000, json_mode=True)})
        d = _extract(_text(cand or {}))
        return _only_seen(d, {_num(n) for n in re.findall(r"\d+(?:[.,]\d+)*", text)}) if d else None
    except Exception as e:
        log.warning("Fiyat araması hatası: %s", e)
        return None


# ── Doğrulama ──────────────────────────────────────────────────
def _day(v, today: date) -> Optional[date]:
    try:
        d = date.fromisoformat(str(v)[:10])
    except ValueError:
        return None
    return d if d <= today else None


def agree(rows: list, field: str, lo: float, hi: float, today: date, window: int = 3, max_age: int = 10) -> Optional[dict]:
    """
    Sitelerin oylaması: yeni tarihli kaynaklarda birbirini tutan (SAME) en kalabalık fiyat kümesi. İki ayrı site şart.
    Tarihsiz kaynak oy verir ama tek başına küme kuramaz. Eşitlikte tarihi yeni olan kazanır; tarih de eşitse karar yok.
    """
    seen, pts = set(), []
    for r in rows:
        if not isinstance(r, dict):
            continue
        site = re.sub(r"^(https?://)?(www\.)?", "", str(r.get("site") or "").strip().lower()).split("/")[0]
        v = _num(r.get(field))
        if not site or v is None or not lo <= v <= hi or site in seen:
            continue
        seen.add(site)
        pts.append((v, _day(r.get("tarih"), today), site))
    dated = [d for _, d, _ in pts if d]
    if not dated or (today - max(dated)).days > max_age:
        return None
    newest = max(dated)
    pts = [p for p in pts if p[1] is None or (newest - p[1]).days <= window]
    best = []
    for v, _, _ in pts:
        grp = [p for p in pts if abs(p[0] - v) <= SAME * v]
        ds = [p[1] for p in grp if p[1]]
        if len(grp) >= 2 and ds:
            best.append((len(grp), max(ds), statistics.median([p[0] for p in grp]), sorted(p[2] for p in grp)))
    if not best:
        return None
    best.sort(key=lambda b: (b[0], b[1]), reverse=True)
    top = best[0]
    if any(b[:2] == top[:2] and abs(b[2] - top[2]) > SAME * top[2] for b in best[1:]):
        return None
    return {"tl": round(top[2], 2), "tarih": top[1].isoformat(), "siteler": top[3][:4]}


async def refresh(group: str) -> dict:
    """Bir grubun fiyatlarını yeniler. Dönüş: {alan: "yeni" | "aynı" | "bekletildi" | "bulunamadı"}"""
    g = GROUPS[group]
    shape = '{"kaynaklar":[{"site":"ornek.com","tarih":"YYYY-AA-GG",' + ",".join(f'"{f}":0.0' for f in g["fields"]) + "}]}"
    d = await _ask(g["ask"], shape)
    rows = (d or {}).get("kaynaklar")
    rows = rows if isinstance(rows, list) else []
    today, out = datetime.now(TR).date(), {}
    for f, (lo, hi) in g["fields"].items():
        new = next((x for x in (agree(rows, f, lo, hi, today, w, g["max_age"]) for w in g["windows"]) if x), None)
        if not new:
            out[f] = "bulunamadı"
            continue
        new["kontrol"] = int(time.time())
        old = await cache.get_json(f"price:{f}")
        if old and old["tarih"] > new["tarih"] and abs(new["tl"] - old["tl"]) > SAME * old["tl"]:
            out[f] = "bulunamadı"                     # elimizdeki daha yeni tarihli: eski habere dönme
            continue
        if old and abs(new["tl"] - old["tl"]) > JUMP * old["tl"]:
            held = await cache.get_json(f"price:hold:{f}")
            if not held or abs(new["tl"] - held["tl"]) > SAME * held["tl"]:
                await cache.set_json(f"price:hold:{f}", new, 3 * g["every"])
                out[f] = "bekletildi"
                continue
            await slack.send(f"EVrota fiyat: {f} {old['tl']:g} TL'den {new['tl']:g} TL'ye {'çıktı' if new['tl'] > old['tl'] else 'indi'}. "
                             f"İki ayrı sorguda da aynı geldi, yayına alındı. Kaynak: {', '.join(new['siteler'])}")
        out[f] = "aynı" if old and old["tl"] == new["tl"] else "yeni"
        await cache.set_json(f"price:{f}", new, KEEP)
    log.info("Fiyat (%s): %s", group, out)
    return out


async def loop() -> None:
    """Akaryakıt günde bir (saat 07'den sonra), köprü haftada bir. Sonuç alınamazsa 3 saat sonra yeniden, günde en fazla 4 deneme."""
    await asyncio.sleep(60)
    while True:
        try:
            r = cache.client()
            now = datetime.now(TR)
            if config.LIVE_PRICES and config.GEMINI_API_KEY and r is not None and now.hour >= 7:
                for name, g in GROUPS.items():
                    if await r.exists(f"price:done:{name}") or not await r.set(f"price:lock:{name}", "1", nx=True, ex=600):
                        continue
                    if await cache.incr(f"price:try:{name}:{now:%Y%m%d}", 90000) > 4:
                        await r.set(f"price:done:{name}", "0", ex=6 * 3600)
                        continue
                    res = await refresh(name)
                    ok = all(v in ("yeni", "aynı") for v in res.values())
                    # Günlük iş her sabah aynı saatte kalsın diye süre aralıktan biraz kısa
                    await r.set(f"price:done:{name}", "1", ex=g["every"] - 3 * 3600 if ok else 3 * 3600)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("Fiyat güncelleme hatası: %s", e)
        await asyncio.sleep(1800)


# ── Okuma ──────────────────────────────────────────────────────
def _file() -> dict:
    try:
        with open(config.PRICES_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


async def merged_prices() -> dict:
    """/prices: ConfigMap + canlı akaryakıt. ConfigMap'e elle yazılan akaryakıt fiyatı her zaman önceliklidir."""
    d = _file()
    fuel = dict(d.get("fuel") or {})
    dates = []
    for f, key in (("benzin", "benzinTlL"), ("motorin", "motorinTlL")):
        if fuel.get(key) is None:
            p = await cache.get_json(f"price:{f}")
            if p:
                fuel[key] = p["tl"]
                dates.append(p["tarih"])
    if dates:
        fuel.update(source="İstanbul pompa fiyatı", updated=min(dates))
    if d:
        d["fuel"] = fuel
        from . import tarife                               # tarife bu modülü kullanıyor, döngü olmasın
        d["charging"] = await tarife.apply(d.get("charging") or {})
    return d


def _near_airport(p) -> Optional[str]:
    name, km = min(((n, _km(p, c)) for n, c in AIRPORTS.items()), key=lambda x: x[1])
    return name if km <= 90 else None


def _crossed(pts: list) -> list:
    """Rota çizgisinin geçtiği köprüler (köprü ortasına 1,2 km'den yakın geçen parça)."""
    out = []
    for key, b in BRIDGES.items():
        kx = 111.32 * math.cos(math.radians(b["lat"]))
        prev = None
        for la, lo in pts:
            q = ((lo - b["lng"]) * kx, (la - b["lat"]) * 110.57)
            if prev and min(abs(q[0]), abs(prev[0])) < 60:
                dx, dy = q[0] - prev[0], q[1] - prev[1]
                L = dx * dx + dy * dy
                t = max(0.0, min(1.0, -(prev[0] * dx + prev[1] * dy) / L)) if L else 0.0
                if math.hypot(prev[0] + t * dx, prev[1] + t * dy) < 1.2:
                    out.append(key)
                    break
            prev = q
    return out


async def compare(res: dict, v: dict, pts: list) -> Optional[dict]:
    """
    /route/plan cevabına eklenen karşılaştırma. Tutarlar TEK YÖN ve araç başınadır; kişi sayısı, gidiş dönüş ve köprü
    seçimini uygulama telefonda hesaplar (sunucuya yeniden istek gitmez).
    Elektrik: yolun tamamında harcanan enerji x ortalama hızlı şarj fiyatı (costTl sadece yolda alınan şarjdır).
    """
    km = float(res["distanceKm"])
    if km < 20 or len(pts) < 2:
        return None
    d = await merged_prices()
    dc, fuel = (d.get("charging") or {}).get("dcAvgTlKwh"), d.get("fuel") or {}
    kwh = km / max(1, res["realRangeKm"]) * v["batteryKwh"]
    gas, diesel = _CONSUMPTION.get((v.get("body") or "").strip().lower(), _CONSUMPTION["sedan"])

    def fuel_row(price, l100):
        if not isinstance(price, (int, float)):
            return None
        return {"tl": round(km / 100 * l100 * price), "l100": l100, "fiyat": price, "dk": res["driveMin"]}

    bridges = []
    for key in _crossed(pts):
        p = await cache.get_json(f"price:{key}") or {}
        bridges.append({"ad": BRIDGES[key]["ad"], "tl": round(p.get("tl") or BRIDGES[key]["tl"])})
    a, b = _near_airport(pts[0]), _near_airport(pts[-1])
    fly = a and b and a != b and _km(AIRPORTS[a], AIRPORTS[b]) >= 250
    return {
        "elektrikli": {"tl": round(kwh * dc), "kwh": round(kwh), "fiyat": dc, "dk": res["totalMin"]}
        if isinstance(dc, (int, float)) else None,
        "benzinli": fuel_row(fuel.get("benzinTlL"), gas), "dizel": fuel_row(fuel.get("motorinTlL"), diesel),
        "yakitTarihi": fuel.get("updated"), "kopruler": bridges,
        "ucak": {"nereden": a, "nereye": b} if fly else None,      # doluysa GET /trip/flight ile bilet fiyatı sorulur
        "not": "Otoyol ücretleri dahil değildir. Akaryakıt İstanbul pompa fiyatıdır, tüketimler yaklaşıktır.",
    }


# ── Uçak ───────────────────────────────────────────────────────
_running: dict = {}


async def _fetch_flight(a: str, b: str) -> dict:
    key = f"flight:{a}:{b}"
    none = {"durum": "yok"}
    day = datetime.now(TR).strftime("%Y%m%d")
    if await cache.incr(f"flight:cap:{day}", 90000) > config.FLIGHT_DAILY_CAP:
        return none
    d = await _ask(f"{a} {b} arası aktarmasız uçak bileti, önümüzdeki 30 gün içinde kişi başı tek yön en ucuz fiyat kaç TL? "
                   "Bilet sitelerine bak (enuygun, turna, obilet, Google Uçuşlar, havayolları). Aktarmalı ve gidiş dönüş fiyatını yazma. "
                   "Bu iki şehir arasında aktarmasız sefer olup olmadığını da açıkça yaz.",
                   '{"aktarmasiz":true,"teklifler":[{"site":"ornek.com","tl":0}]}')
    rows = (d or {}).get("teklifler")
    by_site = {}
    for r in rows if isinstance(rows, list) else []:
        t = _num(r.get("tl")) if isinstance(r, dict) else None
        if t and 400 <= t <= 25000 and r.get("site"):
            by_site.setdefault(str(r["site"]).lower(), t)
    if d is None:
        await cache.set_json(key, none, 2 * 3600)        # geçici hata: kısa süre sonra yeniden
        return none
    if d.get("aktarmasiz") is False or len(by_site) < 2:
        await cache.set_json(key, none, 3 * 86400 if d.get("aktarmasiz") is False else 12 * 3600)
        return none
    # Siteler farklı günleri gösterir: en düşük tek fiyat yerine alt ortanca (tek hatalı ucuz rakam sonucu bozmasın)
    air = _km(AIRPORTS[a], AIRPORTS[b])
    out = {"durum": "var", "tl": round(statistics.median_low(list(by_site.values()))),
           "havadaDk": int(5 * round((30 + air / 12) / 5)), "tarih": datetime.now(TR).date().isoformat(),
           "not": "Kişi başı, tek yön, yaklaşık başlangıç fiyatı. Bagaj ve havalimanı yolu hariç."}
    await cache.set_json(key, out, config.FLIGHT_TTL)
    return out


async def flight(a: str, b: str) -> dict:
    """Önbellekte yoksa arar; WAIT saniyede bitmezse "hazirlaniyor" döner, arama arka planda sürer (uygulama yeniden sorar)."""
    if a not in AIRPORTS or b not in AIRPORTS or a == b:
        return {"durum": "yok"}
    a, b = sorted((a, b))                                  # iki yön aynı kayıt: arama sayısı yarıya iner
    hit = await cache.get_json(f"flight:{a}:{b}")
    if hit:
        return hit
    if not (config.LIVE_PRICES and config.GEMINI_API_KEY and cache.client()):
        return {"durum": "yok"}
    task = _running.get((a, b))
    if task is None:
        task = _running[(a, b)] = asyncio.create_task(_fetch_flight(a, b))
        task.add_done_callback(lambda _: _running.pop((a, b), None))
    try:
        return await asyncio.wait_for(asyncio.shield(task), config.FLIGHT_WAIT)
    except asyncio.TimeoutError:
        return {"durum": "hazirlaniyor"}


async def _main() -> int:
    await cache.connect()
    if cache.client() is None or not config.GEMINI_API_KEY:
        print("Redis ya da GEMINI_API_KEY yok")
        return 1
    bad = 0
    for name, g in GROUPS.items():
        res = await refresh(name)
        for f in g["fields"]:
            p = await cache.get_json(f"price:{f}")
            bad += not p
            print(f"{f:10} {res[f]:11}", f"{p['tl']:>9.2f} TL  {p['tarih']}  {', '.join(p['siteler'])}" if p else "fiyat yok")
    config.FLIGHT_WAIT = 150
    await cache.client().delete("flight:Antalya:İstanbul")          # önceki denemenin "yok" kaydı kalmasın
    print("İstanbul-Antalya uçak:", await flight("İstanbul", "Antalya"))
    await cache.close()
    return 1 if bad else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sys.exit(asyncio.run(_main()))
