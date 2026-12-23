"""
EVrota AI asistanı: POST /agent/chat

Gemini "function calling" ile çalışır. Model kendi bilgisinden uydurmak yerine
EVrota'nın gerçek verisini araç (tool) olarak çağırır:
  - yakin_istasyonlar   : kullanıcının konumuna göre şarj istasyonları + anlık doluluk
  - arac_ara            : katalogda araç arama / filtreleme (menzil, kasa, batarya)
  - arac_karsilastir    : 2-3 aracı teknik verilerle yan yana
  - yolculuk_hesapla    : mesafe + araç + senaryo → şarj durağı sayısı ve süresi
  - maliyet_hesapla     : km + tüketim + kWh fiyatı → tutar
  - rota_planla         : şarj duraklı rota (ara durak, firma tercihi, kayıtlı ev/iş); uygulamaya "Rotayı aç" eylemi
  - kayitli_yere_git    : kayıtlı ev/iş yerine yol tarifi (uygulama Google Maps'i açar)

Güvenlik/maliyet: cihaz başına günlük mesaj sınırı, mesaj ve geçmiş uzunluk sınırı,
en fazla 4 araç-çağrısı turu, "thinking" kapalı (token tasarrufu).
"""
import asyncio
import json
import logging
import math
import re
import time
from typing import Awaitable, Callable, Optional

import httpx

from . import cache, config, news, occupancy, places, prayer, route_planner

log = logging.getLogger("evrota.agent")

SCENARIOS = {"wltp": 1.0, "yaz": 0.85, "otoyol": 0.70, "kis": 0.68, "kis_otoyol": 0.55}

SYSTEM = """Sen EVrota uygulamasının elektrikli araç asistanısın. Türkiye'deki EV sürücülerine yardım edersin.
Kurallar:
- Türkçe, samimi ve kısa yaz (genelde 2-6 cümle ya da kısa maddeler).
- İstasyon, araç, menzil, yolculuk ve maliyet sorularında MUTLAKA araçları (fonksiyonları) kullan; teknik değer uydurma.
- Katalogda olmayan araç için genel bilgi verebilirsin ama "katalogda yok, değerler yaklaşık" de.
- Bugünün tarihi: {today}. Bilgilerin bu tarihten eski olabilir.
- Şarj ücreti (kWh fiyatı) sorulursa ÖNCE sarj_fiyatlari fonksiyonunu kullan; verinin tarihini ve kaynağını söyle,
  "ödeme öncesi operatörün uygulamasından doğrula" diye ekle. Orada olmayan operatör için internette_ara kullan.
- Güncel olabilecek her şeyde (fiyatlar, zamlar, yeni modeller, araç satış fiyatları, teşvikler, yönetmelikler,
  yeni istasyonlar, haberler) hafızandan rakam VERME; internette_ara ile bak ve kaynağın adını yaz.
  Arama sonuç vermezse bilmediğini açıkça söyle.
- Konum gerekiyorsa ve verilmediyse kullanıcıdan uygulamada konum iznini açmasını iste.
- Elektrikli araçlar, şarj, batarya bakımı, yolculuk planı dışındaki konularda kibarca konuya dön.
- Güvenlikle ilgili konularda (ör. arızalı soket, yanık kablo) önce güvenliği öner.
- İstasyon önerdiğinde uygulama, cevabının altında o istasyonları "Yol tarifi" ve "Haritada gör" düğmeli
  kartlar olarak OTOMATİK gösterir. Bu yüzden "link veremiyorum" deme; "aşağıdaki karta dokunarak yol
  tarifini başlatabilirsin" de. Uygulamada olmayan ekranlardan veya düğmelerden bahsetme.
- İstasyon adını yazarken firma adını ve mesafeyi de yaz (ör. "Eşarj, 350 m, 2 boş soket, 180 kW").
- En fazla 3 istasyon öner (uygulama da 3 kart gösterir); aralarında en uygununu söyle.
- Doluluk: bos_soket boş (null) ise o an bilinmiyor demektir, "boş" DEME. bos_soket varsa bilgi_dk_once kaç dakika
  önceki bilgi olduğunu söyler; 15 dakikadan eskiyse bunu belirt ("40 dk önce 2 boştu").
- Biçim: maddeleri "- " ile başlat; yıldız, "·", ok işareti ve emoji kullanma. Ondalıkları virgülle yaz (1,1 km).
- Namaz vakti sorulursa namaz_vakitleri kullan (konumdan hesaplanır); vakit uydurma.
- Kullanıcı "eve git", "işe götür" gibi kayıtlı yerine gitmek isterse kayitli_yere_git kullan; uygulama Google Maps
  yol tarifini kendisi açar. Şarj duraklı yolculuk isterse (ör. "eve şarj duraklı rota", "Antalya'ya rota çiz")
  rota_planla kullan; varış "ev" ya da "iş" olabilir. Ara durak ("Bolu'da dur") ve firma tercihi ("sadece ZES")
  varsa onları da ver. Rota planlanınca uygulama "Rotayı aç" düğmesi gösterir, kullanıcıya bundan bahset.
Kullanıcı bağlamı: {ctx}"""

TOOLS = [{"functionDeclarations": [
    {"name": "yakin_istasyonlar",
     "description": "Kullanıcının konumuna yakın şarj istasyonlarını ve anlık boş soket sayılarını getirir.",
     "parameters": {"type": "object", "properties": {
         "yaricap_km": {"type": "integer", "description": "Arama yarıçapı km (1-30), varsayılan 5"},
         "operator": {"type": "string", "description": "İsteğe bağlı firma: " + ", ".join(places.OPERATOR_NAMES)},
         "sadece_bos": {"type": "boolean", "description": "Sadece boş soketi olanlar"},
         "min_kw": {"type": "integer", "description": "En az güç kW (ör. DC hızlı için 50)"}}}},
    {"name": "arac_ara",
     "description": "EVrota araç kataloğunda arama/filtreleme. Marka/model metni veya kriterlerle.",
     "parameters": {"type": "object", "properties": {
         "metin": {"type": "string", "description": "Marka veya model, ör. 'togg', 'model y'"},
         "min_menzil_km": {"type": "integer"}, "kasa": {"type": "string", "description": "SUV, Sedan, Hatchback..."},
         "sirala": {"type": "string", "enum": ["menzil", "sarj", "verim"]}, "adet": {"type": "integer"}}}},
    {"name": "arac_karsilastir",
     "description": "2-3 aracı katalog verileriyle karşılaştırır (menzil senaryoları, şarj, tüketim).",
     "parameters": {"type": "object", "properties": {
         "arac_idleri": {"type": "array", "items": {"type": "string"}, "description": "Katalog id'leri (arac_ara ile bul)"}},
         "required": ["arac_idleri"]}},
    {"name": "yolculuk_hesapla",
     "description": "Bir araçla belirli mesafede kaç şarj durağı ve ne kadar şarj süresi gerektiğini hesaplar.",
     "parameters": {"type": "object", "properties": {
         "arac_id": {"type": "string"}, "mesafe_km": {"type": "integer"},
         "senaryo": {"type": "string", "enum": list(SCENARIOS)},
         "baslangic_yuzde": {"type": "integer", "description": "Çıkıştaki şarj %, varsayılan 90"}},
         "required": ["arac_id", "mesafe_km"]}},
    {"name": "rota_planla",
     "description": "Kullanıcının konumundan bir varış yerine, aracına göre şarj duraklı rota planlar (durak, şarj süresi, varış %).",
     "parameters": {"type": "object", "properties": {
         "varis": {"type": "string", "description": "Varış yeri, ör. 'Antalya', 'Ankara Kızılay'; kayıtlı yerler için 'ev' ya da 'iş'"},
         "baslangic_yuzde": {"type": "integer", "description": "Çıkıştaki şarj %, bilinmiyorsa 80"},
         "ara_duraklar": {"type": "array", "items": {"type": "string"}, "description": "Yolda uğranacak yerler (en fazla 3), ör. ['Bolu']"},
         "firmalar": {"type": "array", "items": {"type": "string"},
                      "description": "Sadece bu firmalarda şarj (tercih): " + ", ".join(places.OPERATOR_NAMES)},
         "mola": {"type": "string", "enum": ["namaz", "yemek", "namaz_yemek", "dinlenme"],
                  "description": "Şarj duraklarını namaz vakitlerine, yemek saatlerine ya da 2 saatte bir dinlenmeye denk getir"}},
         "required": ["varis"]}},
    {"name": "namaz_vakitleri",
     "description": "Kullanıcının şu anki konumuna göre bugünün namaz vakitleri ve sıradaki vakit (hesaplanmış, yaklaşık).",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "kayitli_yere_git",
     "description": "Kullanıcının uygulamada kayıtlı ev ya da iş yerine Google Maps yol tarifini açar (şarj durağı hesaplamaz).",
     "parameters": {"type": "object", "properties": {
         "yer": {"type": "string", "enum": ["ev", "is"]}}, "required": ["yer"]}},
    {"name": "sarj_fiyatlari",
     "description": "Türkiye'deki şarj operatörlerinin güncel AC/DC kWh fiyatları (EVrota'nın düzenli güncellediği liste, tarihli).",
     "parameters": {"type": "object", "properties": {
         "operator": {"type": "string", "description": "İsteğe bağlı operatör adı, ör. ZES, Trugo, Eşarj"}}}},
    {"name": "internette_ara",
     "description": "Güncel bilgi için internette arar (Google). Fiyat, zam, yeni model, teşvik, haber gibi değişebilen konularda kullan.",
     "parameters": {"type": "object", "properties": {
         "sorgu": {"type": "string", "description": "Türkçe arama sorgusu, ör. 'Trugo DC şarj fiyatı Kasım 2026'"}},
         "required": ["sorgu"]}},
    {"name": "maliyet_hesapla",
     "description": "Mesafe, tüketim ve kWh fiyatıyla şarj maliyetini hesaplar.",
     "parameters": {"type": "object", "properties": {
         "mesafe_km": {"type": "integer"}, "arac_id": {"type": "string"},
         "kwh_fiyat_tl": {"type": "number", "description": "Bilinmiyorsa boş bırak; DC ortalama kullanılır"}},
         "required": ["mesafe_km"]}},
]}]


AVAIL_FRESH_S = 3 * 3600


def _clean(text: str) -> str:
    """Uygulama düz metin gösterir: yıldızlı madde ve kalın işaretleri, "·" ve ok işaretleri temizlenir."""
    t = re.sub(r"(?m)^(\s*)[*•]\s+", r"\1- ", text or "")
    t = t.replace("**", "")
    t = re.sub(r"\s*·\s*", ", ", t)
    return re.sub(r"\s*→\s*", " - ", t).replace("≈", "yaklaşık ")


def _v(x: dict) -> dict:
    cons = round(x["batteryKwh"] / x["rangeWltp"] * 100, 1)
    return {"id": x["id"], "ad": f'{x["brand"]} {x["model"]}', "kasa": x.get("body"),
            "batarya_kwh": x["batteryKwh"], "wltp_km": x["rangeWltp"],
            "gercek_yaz_km": int(x["rangeWltp"] * 0.85), "otoyol_km": int(x["rangeWltp"] * 0.70),
            "kis_otoyol_km": int(x["rangeWltp"] * 0.55), "tuketim_kwh_100km": cons,
            "dc_kw": x["dcMaxKw"], "dc_10_80_dk": x["dc10to80Min"], "ac_kw": x["acMaxKw"]}


def _find(cat: list, vid: Optional[str]) -> Optional[dict]:
    return next((x for x in cat if x["id"] == vid), None) if vid else None


def _avg_dc_price() -> Optional[float]:
    try:
        with open(config.PRICES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        ch = data.get("charging") or {}
        if isinstance(ch.get("dcAvgTlKwh"), (int, float)):
            return float(ch["dcAvgTlKwh"])
        vals = [o.get("dcTlKwh") or o.get("dc") for o in ch.get("operators", [])]
        vals = [v for v in vals if isinstance(v, (int, float))]
        return round(sum(vals) / len(vals), 2) if vals else None
    except Exception:
        return None


def _prices_data() -> dict:
    try:
        with open(config.PRICES_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


async def _web_search(query: str, device: str) -> dict:
    """Gemini + Google Search ile güncel bilgi: kısa özet ve kaynaklar. 6 saat önbellek, cihaz ve günlük sınır."""
    query = " ".join(str(query).split())[:160]
    if not query:
        return {"hata": "Sorgu boş"}
    if not config.GEMINI_API_KEY:
        return {"hata": "İnternet araması şu an kullanılamıyor"}
    key = "agent:web:" + query.lower()
    hit = await cache.get_json(key)
    if hit:
        return hit
    day = time.strftime("%Y%m%d", time.gmtime())
    if await cache.incr(f"agent:webd:{device}:{day}", 90000) > config.AGENT_WEB_PER_DEVICE or \
            await cache.incr(f"agent:webt:{day}", 90000) > config.AGENT_WEB_DAILY:
        return {"hata": "Bugünkü internet araması sınırı doldu; bildiklerinle ve tarih belirterek cevap ver"}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{config.GEMINI_MODEL}:generateContent"
    body = {"systemInstruction": {"parts": [{"text":
                "Türkiye'deki elektrikli araç kullanıcısı için internette ara. Bulduğun en güncel bilgiyi kısa maddelerle, "
                "rakamları ve bilginin tarihini belirterek Türkçe özetle. Emin olmadığın rakamı yazma. Bugün: "
                + time.strftime("%d.%m.%Y")}]},
            "contents": [{"role": "user", "parts": [{"text": query}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": config.gemini_config(config.GEMINI_MODEL, 0.2, 700)}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0)) as client:
            r = await client.post(url, headers={"x-goog-api-key": config.GEMINI_API_KEY}, json=body)
        if r.status_code != 200:
            log.warning("İnternet araması HTTP %s: %s", r.status_code, r.text[:200])
            return {"hata": "İnternet araması şu an yapılamadı"}
        cand = (r.json().get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or []).strip()
        chunks = (cand.get("groundingMetadata") or {}).get("groundingChunks") or []
        sources = []
        for c in chunks:
            w = c.get("web") or {}
            if w.get("title") and w["title"] not in sources:
                sources.append(w["title"])
        out = {"ozet": text[:1800], "kaynaklar": sources[:5], "tarih": time.strftime("%d.%m.%Y")}
        if text:
            await cache.set_json(key, out, 6 * 3600)
        return out
    except Exception as e:
        log.warning("İnternet araması hatası: %s", e)
        return {"hata": "İnternet araması şu an yapılamadı"}


async def _run_tool(name: str, args: dict, ctx: dict, stations_fn) -> dict:
    cat = news._catalog()
    if name == "sarj_fiyatlari":
        d = _prices_data()
        ch = d.get("charging") or {}
        ops = ch.get("operators") or []
        want = str(args.get("operator") or "").strip().lower()
        if want:
            ops = [o for o in ops if want in str(o.get("name", "")).lower()] or ops
        if not ops:
            return {"hata": "Fiyat listesi tanımlı değil; internette_ara ile bak"}
        return {"guncelleme": d.get("updated"), "kaynak": ch.get("source"), "not": ch.get("note"),
                "dc_ortalama": ch.get("dcAvgTlKwh"), "ac_ortalama": ch.get("acAvgTlKwh"), "operatorler": ops[:15]}
    if name == "internette_ara":
        return await _web_search(args.get("sorgu", ""), ctx.get("_device", "?"))
    if name == "yakin_istasyonlar":
        if ctx.get("lat") is None:
            return {"hata": "Konum yok. Kullanıcı uygulamada konum iznini açmalı."}
        r = max(1, min(int(args.get("yaricap_km") or 5), 30))
        op = args.get("operator")
        if op not in places.OPERATOR_NAMES:
            op = None
        try:
            payload = await stations_fn(ctx["lat"], ctx["lng"], r * 1000, op)
        except Exception:
            return {"hata": "İstasyon bilgisi şu an alınamıyor"}
        out, unknown = [], 0
        now = time.time()
        for s in payload["stations"]:
            # Doluluk 3 saatten eskiyse "şu an boş" sayılmaz (uygulamadaki istasyon kartıyla aynı kural)
            upd = s.get("updated")
            fresh = s.get("availableCount") is not None and upd is not None and now - float(upd) <= AVAIL_FRESH_S
            if not fresh:
                s = {**s, "availableCount": None}
            if (s.get("maxKw") or 0) >= int(args.get("min_kw") or 0) and not fresh:
                unknown += 1
            if args.get("sadece_bos") and not (s.get("availableCount") or 0):
                continue
            if (s.get("maxKw") or 0) < int(args.get("min_kw") or 0):
                continue
            # Uygulamada tıklanabilir kart olarak gösterilecek yerler (model bunları "Yol tarifi" kartıyla verir)
            ctx.setdefault("_places", {})[s["id"]] = {
                "id": s["id"], "name": s["name"], "operator": s.get("operator"), "lat": s["lat"], "lng": s["lng"],
                "distance": s["distance"], "available": s.get("availableCount"), "total": s.get("totalCount"),
                "maxKw": s.get("maxKw"), "address": s.get("address"), "mapsUri": s.get("mapsUri"),
                "ageMin": int((now - float(upd)) // 60) if fresh else None}
            out.append({"ad": s["name"], "firma": s.get("operator"), "mesafe_m": s["distance"], "adres": s.get("address"),
                        "max_kw": s.get("maxKw"), "bos_soket": s.get("availableCount"), "toplam": s.get("totalCount"),
                        "bilgi_dk_once": int((now - float(upd)) // 60) if fresh else None,
                        "soketler": [f'{c["type"]} {c["kw"]}kW x{c["count"]}' for c in s.get("connectors", [])][:4]})
        # Doluluk geçmişi: "bu saatte genelde ne kadar boş" (yeterli veri varsa)
        by_name = {s["name"]: s["id"] for s in payload["stations"]}
        for o in out[:8]:
            sid = by_name.get(o["ad"])
            pat = await occupancy.pattern(sid) if sid else None
            if pat and pat.get("enough") and pat.get("now") is not None:
                o["bu_saatte_genelde_bos_orani"] = pat["now"]
                o["bugun_en_bos_saatler"] = pat["bestHours"]
        res = {"istasyonlar": out[:8], "toplam_bulunan": len(out), "yaricap_km": r, "dolulugu_bilinmeyen": unknown}
        if args.get("sadece_bos") and not out and unknown:
            res["not"] = ("Yakında güncel doluluk bilgisi olan boş istasyon yok; bu dolu oldukları anlamına gelmez. "
                          "sadece_bos olmadan tekrar ara ve en yakınları doluluğu bilinmiyor diyerek öner.")
        return res
    if name == "arac_ara":
        res = cat
        t = (args.get("metin") or "").lower().strip()
        if t:
            res = [x for x in res if all(w in f'{x["brand"]} {x["model"]}'.lower() for w in t.split())]
        if args.get("min_menzil_km"):
            res = [x for x in res if x["rangeWltp"] >= int(args["min_menzil_km"])]
        if args.get("kasa"):
            res = [x for x in res if (x.get("body") or "").lower() == args["kasa"].lower()]
        key = {"menzil": lambda x: -x["rangeWltp"], "sarj": lambda x: x["dc10to80Min"],
               "verim": lambda x: x["batteryKwh"] / x["rangeWltp"]}.get(args.get("sirala") or "menzil")
        res = sorted(res, key=key)[:max(1, min(int(args.get("adet") or 5), 8))]
        return {"araclar": [_v(x) for x in res], "katalog_buyuklugu": len(cat)}
    if name == "arac_karsilastir":
        vs = [v for v in (_find(cat, i) for i in (args.get("arac_idleri") or [])[:3]) if v]
        return {"araclar": [_v(x) for x in vs]} if vs else {"hata": "Araç bulunamadı; önce arac_ara kullan"}
    if name == "yolculuk_hesapla":
        v = _find(cat, args.get("arac_id")) or _find(cat, ctx.get("vehicleId"))
        if not v:
            return {"hata": "Araç bulunamadı"}
        f = SCENARIOS.get(args.get("senaryo") or "otoyol", 0.70)
        real = v["rangeWltp"] * f
        start = max(20, min(int(args.get("baslangic_yuzde") or 90), 100))
        first = real * (start - 10) / 100
        leg = real * 0.70
        km = max(1, int(args.get("mesafe_km") or 0))
        stops = 0 if km <= first else math.ceil((km - first) / leg)
        return {"arac": _v(v)["ad"], "senaryo_menzil_km": int(real), "ilk_bacak_km": int(first),
                "sarj_duragi": stops, "toplam_sarj_dk": stops * v["dc10to80Min"],
                "varsayim": f"%{start} ile çıkış, %10'da şarj, %10→%80 dolum"}
    if name == "namaz_vakitleri":
        if ctx.get("lat") is None:
            return {"hata": "Konum yok. Kullanıcı uygulamada konum iznini açmalı."}
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone(timedelta(hours=3)))
        t = prayer.times(ctx["lat"], ctx["lng"], now.date())
        names = {"imsak": "İmsak", "gunes": "Güneş", "ogle": "Öğle", "ikindi": "İkindi", "aksam": "Akşam", "yatsi": "Yatsı"}
        cur = now.hour * 60 + now.minute
        nxt = next(((names[k], v) for k, v in t.items() if v > cur), None)
        if nxt is None:      # yatsıdan sonra: yarının imsakı
            nxt = ("İmsak (yarın)", 1440 + prayer.times(ctx["lat"], ctx["lng"], (now + timedelta(days=1)).date())["imsak"])
        fmt = lambda m: f"{(m % 1440) // 60:02d}:{m % 60:02d}"
        return {"vakitler": {names[k]: fmt(v) for k, v in t.items()},
                "siradaki": {"vakit": nxt[0], "saat": fmt(nxt[1]), "kalan_dk": nxt[1] - cur},
                "not": "Konuma göre hesaplanmıştır, Diyanet takviminden birkaç dakika farklı olabilir."}
    if name == "kayitli_yere_git":
        key = "is" if str(args.get("yer", "")).lower() in ("is", "iş") else "ev"
        label, low, to = ("İş", "iş", "işe") if key == "is" else ("Ev", "ev", "eve")
        if not (ctx.get("saved") or {}).get(key):
            return {"hata": f"Kullanıcının kayıtlı {low} yeri yok. Rota sekmesinde '{label} ekle' ile haritadan kaydedebilir."}
        _action(ctx, {"type": "nav_saved", "key": key})
        return {"tamam": True, "not": f"Uygulama {to} Google Maps yol tarifini açıyor"}
    if name == "rota_planla":
        if ctx.get("lat") is None:
            return {"hata": "Konum yok. Kullanıcı uygulamada konum iznini açmalı."}
        varis = str(args.get("varis", "")).strip()[:120]
        key = _saved_key(varis)
        saved = (ctx.get("saved") or {}).get(key) if key else None
        if key and not saved:
            return {"hata": f"Kullanıcının kayıtlı {'iş' if key == 'is' else 'ev'} yeri yok; Rota sekmesinden kaydedebilir."}
        if saved:
            dest = _saved_dest(saved)
            varis = saved.get("name") or varis
        else:
            dest = {"address": varis + ", Türkiye"}
        via_names = [str(x).strip()[:80] for x in (args.get("ara_duraklar") or []) if str(x).strip()][:3]
        want = {str(x).strip().lower() for x in (args.get("firmalar") or [])}
        ops = [o for o in places.OPERATOR_NAMES if o.lower() in want]
        soc = max(10, min(int(args.get("baslangic_yuzde") or 80), 100))
        res = await route_planner.plan(ctx.get("_device", "agent"),
            {"location": {"latLng": {"latitude": round(ctx["lat"], 3), "longitude": round(ctx["lng"], 3)}}},
            dest, ctx.get("vehicleId"), soc,
            via=[{"address": n + ", Türkiye"} for n in via_names], operators=ops,
            breaks_kind=args.get("mola") if args.get("mola") in route_planner.BREAK_KINDS else None)
        if "error" in res:
            return {"hata": res["error"]}
        act = {"type": "route", "dest": varis, "startSoc": soc, "via": via_names, "operators": ops,
               "breaks": args.get("mola") if args.get("mola") in route_planner.BREAK_KINDS else None}
        if saved:
            act.update({"key": key})
        _action(ctx, act)
        for s in res["stops"]:
            ctx.setdefault("_places", {})[s["id"]] = {
                "id": s["id"], "name": s["name"], "operator": s.get("operator"), "lat": s["lat"], "lng": s["lng"],
                "distance": int(s["routeKm"] * 1000), "available": s.get("available"), "total": s.get("total"),
                "maxKw": s.get("maxKw"), "address": s.get("address"), "mapsUri": None}
        return {"mesafe_km": res["distanceKm"], "surus_dk": res["driveMin"], "toplam_dk": res["totalMin"],
                "varis_yuzde": res["arriveSoc"], "varsayim": res["assumptions"], "uyarilar": res["warnings"],
                "varis_saati": res.get("arriveAt"), "mola_notlari": res.get("breakNotes") or [],
                "duraklar": [{"ad": s["name"], "firma": s["operator"], "rota_km": s["routeKm"], "kw": s["maxKw"],
                              "varis_yuzde": s["arriveSoc"], "cikis_yuzde": s["departSoc"], "sarj_dk": s["chargeMin"],
                              "varis_saati": s.get("arriveAt"), "mola": [b["label"] for b in s.get("breaks") or []],
                              "yakindaki_yer": (s.get("nearby") or {}).get("name")}
                             for s in res["stops"]]}
    if name == "maliyet_hesapla":
        v = _find(cat, args.get("arac_id")) or _find(cat, ctx.get("vehicleId"))
        cons = (v["batteryKwh"] / v["rangeWltp"] * 100 * 1.15) if v else 18.0
        price = args.get("kwh_fiyat_tl") or _avg_dc_price()
        km = max(1, int(args.get("mesafe_km") or 0))
        kwh = km * cons / 100
        return {"kwh": round(kwh, 1), "tuketim_kwh_100km": round(cons, 1),
                "kwh_fiyat_tl": price, "tutar_tl": round(kwh * price) if price else None,
                "not": None if price else "Güncel kWh fiyatı tanımlı değil; kullanıcıya fiyatı sor"}
    return {"hata": "Bilinmeyen fonksiyon"}


def _action(ctx: dict, a: dict) -> None:
    """Uygulamanın kendisinin yapacağı eylem (yol tarifi aç, rotayı aç). Aynı türden sonuncusu geçerli."""
    acts = [x for x in ctx.get("_actions", []) if x.get("type") != a.get("type")]
    ctx["_actions"] = acts + [a]


def _saved_key(text: str) -> Optional[str]:
    t = text.lower().replace("'", "").replace("’", "").strip()
    if t in ("ev", "eve", "evim", "evime", "ev adresim"):
        return "ev"
    if t in ("iş", "is", "işe", "ise", "iş yeri", "işyeri", "iş yerim", "işyerim", "ofis"):
        return "is"
    return None


def _saved_dest(s: dict) -> dict:
    if s.get("lat") is not None and s.get("lng") is not None:
        return {"location": {"latLng": {"latitude": round(s["lat"], 3), "longitude": round(s["lng"], 3)}}}
    if s.get("placeId"):
        return {"placeId": s["placeId"]}
    return {"address": (s.get("name") or "") + ", Türkiye"}


class _ProviderDown(Exception):
    """Sağlayıcı kullanılamıyor (kredi bitti, anahtar yok, bağlantı yok) → yedeğe geç."""


async def _gemini(client, system: str, history: list, ctx: dict, stations_fn, used_tools: list) -> str:
    contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["text"]}]}
                for m in history]
    model = config.AGENT_GEMINI_MODEL

    def _url(m: str) -> str:
        return f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"

    def _gen(m: str) -> dict:
        g = config.gemini_config(m, 0.4, 1024)
        if "thinkingConfig" in g and "thinkingLevel" in g["thinkingConfig"]:
            g["thinkingConfig"]["thinkingLevel"] = config.AGENT_THINKING_LEVEL
        return g

    url = _url(model)
    for _ in range(5):
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents, "tools": TOOLS,
                "generationConfig": _gen(model)}
        r = None
        for attempt in range(2):          # anlık bağlantı kopmasında bir kez daha dene
            try:
                r = await client.post(url, headers={"x-goog-api-key": config.GEMINI_API_KEY}, json=body)
                break
            except httpx.HTTPError as e:
                if attempt == 1:
                    raise _ProviderDown(f"Gemini bağlantı: {type(e).__name__}: {e}")
                await asyncio.sleep(1.5)
        if r.status_code == 400 and "thinking" in r.text.lower():
            # Model bu düşünme seviyesini desteklemiyorsa "low" ile bir kez daha dene
            # (ayarsız bırakmak modelin varsayılan, en yavaş düşünme seviyesine düşürüyor)
            log.warning("Gemini düşünme ayarı kabul edilmedi, low ile deneniyor: %s", r.text[:160])
            body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "low"}
            r = await client.post(url, headers={"x-goog-api-key": config.GEMINI_API_KEY}, json=body)
        if r.status_code in (400, 404) and model != config.GEMINI_MODEL:
            # Asistanın hızlı modeli bu isteği kabul etmedi: ana modelle tekrar dene (bu sohbet boyunca)
            log.warning("Asistan modeli %s HTTP %s, %s ile deneniyor: %s", model, r.status_code,
                        config.GEMINI_MODEL, r.text[:160])
            model, url = config.GEMINI_MODEL, _url(config.GEMINI_MODEL)
            body["generationConfig"] = _gen(model)
            r = await client.post(url, headers={"x-goog-api-key": config.GEMINI_API_KEY}, json=body)
        if r.status_code in (429, 500, 503):
            # Google tarafında anlık yoğunluk: 2 sn sonra bir kez daha dene
            log.warning("Gemini HTTP %s, 2 sn sonra tekrar deneniyor", r.status_code)
            await asyncio.sleep(2.0)
            try:
                r = await client.post(url, headers={"x-goog-api-key": config.GEMINI_API_KEY}, json=body)
            except httpx.HTTPError as e:
                raise _ProviderDown(f"Gemini bağlantı: {type(e).__name__}: {e}")
        if r.status_code != 200:
            raise _ProviderDown(f"Gemini HTTP {r.status_code}: {r.text[:300]}")
        cand = (r.json().get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not calls:
            return "".join(p.get("text", "") for p in parts).strip()
        contents.append({"role": "model", "parts": parts})
        responses = []
        for c in calls[:4]:
            name, args = c.get("name", ""), c.get("args") or {}
            used_tools.append(name)
            fr = {"name": name, "response": await _run_tool(name, args, ctx, stations_fn)}
            if c.get("id"):
                fr["id"] = c["id"]          # yeni modeller cevabın hangi çağrıya ait olduğunu bekliyor
            responses.append({"functionResponse": fr})
        contents.append({"role": "user", "parts": responses})
    return ""


# OpenAI uyumlu biçim (DeepInfra vb.) için aynı fonksiyon tanımları
OPENAI_TOOLS = [{"type": "function", "function": f} for f in TOOLS[0]["functionDeclarations"]]


async def _openai_compat(client, system: str, history: list, ctx: dict, stations_fn, used_tools: list) -> str:
    """DeepInfra (OpenAI uyumlu) — function calling ile aynı EVrota araçlarını kullanır."""
    msgs = [{"role": "system", "content": system}] + \
           [{"role": m["role"], "content": m["text"]} for m in history]
    url = config.DEEPINFRA_BASE_URL.rstrip("/") + "/chat/completions"
    for _ in range(5):
        body = {"model": config.DEEPINFRA_MODEL, "messages": msgs, "tools": OPENAI_TOOLS,
                "tool_choice": "auto", "temperature": 0.4, "max_tokens": 1024}
        try:
            r = await client.post(url, headers={"Authorization": f"Bearer {config.DEEPINFRA_API_KEY}"}, json=body)
        except httpx.HTTPError as e:
            raise _ProviderDown(f"DeepInfra bağlantı: {e}")
        if r.status_code != 200:
            raise _ProviderDown(f"DeepInfra HTTP {r.status_code}: {r.text[:300]}")
        msg = ((r.json().get("choices") or [{}])[0]).get("message") or {}
        calls = msg.get("tool_calls") or []
        if not calls:
            text = (msg.get("content") or "").strip()
            # Bazı modeller düşünce bloğu döndürür; kullanıcıya göstermeyiz
            if "</think>" in text:
                text = text.split("</think>", 1)[1].strip()
            return text
        msgs.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for c in calls[:4]:
            fn = c.get("function") or {}
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {}
            used_tools.append(name)
            res = await _run_tool(name, args, ctx, stations_fn)
            msgs.append({"role": "tool", "tool_call_id": c.get("id", name), "content": json.dumps(res, ensure_ascii=False)})
    return ""


def _places_for(reply: str, ctx: dict) -> list:
    """Cevapta adı/firması geçen istasyonlar (yoksa en yakın 3) — uygulamada tıklanabilir kart olur."""
    found = list((ctx.get("_places") or {}).values())
    if not found:
        return []
    low = (reply or "").lower()
    named = [p for p in found if p["name"].lower() in low or
             (p.get("operator") and p["operator"] != "Diğer" and p["operator"].lower() in low)]
    pick = named or found
    pick.sort(key=lambda p: p["distance"])
    return pick[:3]


def _providers() -> list:
    """AGENT_PROVIDER sırası: ilk çalışan kullanılır, hata olursa sıradakine geçilir."""
    avail = {"gemini": (bool(config.GEMINI_API_KEY), _gemini),
             "deepinfra": (bool(config.DEEPINFRA_API_KEY), _openai_compat)}
    order = [p.strip() for p in config.AGENT_PROVIDER.split(",") if p.strip()]
    return [(name, avail[name][1]) for name in order if name in avail and avail[name][0]]


async def chat(device: str, messages: list, ctx: dict,
               stations_fn: Callable[..., Awaitable[dict]], limit: Optional[int] = None) -> dict:
    providers = _providers()
    if not providers:
        return {"reply": "Asistan şu an kullanılamıyor.", "available": False}
    day = time.strftime("%Y%m%d", time.gmtime())
    used = await cache.incr(f"agent:d:{device}:{day}", 90000)   # (hata olsa da sayılır: kötüye kullanım koruması)
    limit = limit or config.AGENT_DAILY_LIMIT
    if used > limit:
        extra = "" if limit > config.AGENT_DAILY_LIMIT else " EVrota Premium ile günde 200 mesaj hakkın olur."
        return {"reply": f"Bugünkü asistan mesaj hakkın doldu ({limit}). Yarın tekrar görüşelim!{extra}",
                "available": True, "limited": True, "remaining": 0}

    ctx["_device"] = device
    cat = news._catalog()
    my = _find(cat, ctx.get("vehicleId"))
    ctx_text = (f'kullanıcının aracı: {_v(my)["ad"]} (id {my["id"]})' if my else "kullanıcı araç seçmemiş") + \
               ("; konum var" if ctx.get("lat") is not None else "; konum yok")
    history = []
    for m in messages[-12:]:
        text = str(m.get("text") or "")[:config.AGENT_MAX_CHARS]
        if text:
            history.append({"role": "assistant" if m.get("role") == "assistant" else "user", "text": text})
    if not history or history[-1]["role"] != "user":
        return {"reply": "Bir soru yazar mısın?", "available": True}

    system = SYSTEM.format(ctx=ctx_text, today=time.strftime("%d.%m.%Y"))
    async with httpx.AsyncClient(timeout=httpx.Timeout(40.0, connect=5.0)) as client:
        for name, fn in providers:
            used_tools: list = []
            t0 = time.monotonic()
            try:
                # Toplam süre sınırı: arka arkaya veri sorgularıyla uygulamanın bekleme süresi aşılmasın
                text = await asyncio.wait_for(fn(client, system, history, ctx, stations_fn, used_tools),
                                              config.AGENT_TOTAL_TIMEOUT)
                log.info("Asistan %s (%s): %.1f sn, araçlar: %s", name, config.AGENT_GEMINI_MODEL,
                         time.monotonic() - t0, ",".join(used_tools) or "-")
            except asyncio.TimeoutError:
                log.warning("Asistan %s: %d sn içinde cevap yok (araçlar: %s)", name, config.AGENT_TOTAL_TIMEOUT,
                            ",".join(used_tools) or "-")
                return {"reply": "Cevap uzun sürdü, tekrar dener misin?", "available": True, "timeout": True,
                        "remaining": max(0, limit - used)}
            except _ProviderDown as e:
                log.warning("Asistan sağlayıcısı %s kullanılamadı: %s", name, e)
                continue
            except Exception as e:
                log.exception("Asistan %s hatası: %s", name, e)
                continue
            text = _clean(text)
            return {"reply": text or "Bunu yanıtlayamadım, farklı sorar mısın?", "available": True,
                    "provider": name, "tools": used_tools, "places": _places_for(text, ctx),
                    "actions": ctx.get("_actions", []), "remaining": max(0, limit - used)}
    return {"reply": "Asistan şu an bakımda, kısa süre içinde tekrar açılacak.", "available": False}
