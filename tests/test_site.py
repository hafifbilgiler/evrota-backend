import asyncio
import json

from fastapi.testclient import TestClient

from app import epdk, main, site, tarife, trip_cost


def _r(ad, adres, lat, lng, kw, unvan="ELECTRİP ENERJİ TİCARET ANONİM ŞİRKETİ", marka="zes", yesil="HAYIR", hizmet="HALKA_ACIK"):
    return {"sarjIstasyonuNo": f"ŞRJ/{abs(hash((ad, lat))) % 99999}", "sarjIstasyonuAdi": ad, "adres": adres, "enlem": lat, "boylam": lng, "marka": marka,
            "sarjAgiIsletmecisiUnvan": unvan, "hizmetSekli": hizmet, "yesilSarjIstasyonuMu": yesil,
            "soketler": [{"soketTipi": "DC", "soketTuru": "DC_CCS", "soketGucu": kw}, {"soketTipi": "AC", "soketTuru": "AC_TYPE2", "soketGucu": 22}]}


def _sites():
    raw = [_r("BUCA OTOPARKI", "Menderes Mahallesi 132 Sokağı  No:1 Buca / İZMİR", 38.38, 27.17, 180, yesil="EVET"),
           _r("Konak", "X Cad. No:4 Konak / İZMİR", 38.41, 27.13, 60, "ZEPLİN TURİZM ANONİM ŞİRKETİ", "ZEPLİN CAR rental"),
           _r("Tesis", "Y Mah. 19 Mayıs / SAMSUN", 41.49, 36.08, 22, "NEVA İÇ VE DIŞ TİCARET ANONİM ŞİRKETİ", "NEVA ŞARJ"),
           _r("Filo", "Z Mah. Konak / İZMİR", 38.42, 27.10, 50, hizmet="OZEL")]
    return [{**s, "connectors": json.dumps(s["connectors"])} for s in epdk.build_sites(raw)]


def test_marka():
    assert epdk.operator_for("ELECTRİP ENERJİ TİCARET ANONİM ŞİRKETİ", "M1 AVM") == "ZES"
    assert epdk.operator_for("BAŞKA ENERJİ A.Ş.", "M1 AVM", "Otopriz") == "Otopriz" and epdk.operator_for("EN YAKIT ANONİM ŞİRKETİ", "X") == "Enyakıt"
    assert epdk.brand_label("Diğer", "NEVA ŞARJ", "") == "Neva Şarj" and epdk.brand_label("Diğer", "CHARGING VEHICLES CV", "").startswith("Charging Vehicles")
    assert epdk.title_case("KADIKÖY ÇARŞI IŞIK") == "Kadıköy Çarşı Işık"


def test_ozet_ve_il():
    d = site.build(_sites())
    assert d["ozet"]["toplam"]["nokta"] == 3 and d["ozet"]["iller"][0]["ad"] == "İzmir" and d["ozet"]["iller"][0]["slug"] == "izmir"
    iz = d["il"]["izmir"]
    assert iz["nokta"] == 2 and iz["ultra"] == 1 and iz["hizli"] == 2 and iz["yesil"] == 1 and {x["ad"] for x in iz["ilceler"]} == {"Buca", "Konak"}
    assert iz["enHizli"][0]["ad"] == "Buca Otoparkı" and iz["enHizli"][0]["firma"] == "ZES"
    assert d["il"]["samsun"]["ilceler"][0]["ad"] == "19 Mayıs"
    assert len(d["noktalar"]["izmir"]) == 6 and 6 in d["noktalar"]["izmir"]


def test_uclar(monkeypatch):
    d = site.build(_sites())

    async def hazir():
        return d
    monkeypatch.setattr(site, "_load", hazir)
    c = TestClient(main.app)
    assert c.get("/site/ozet").json()["toplam"]["firma"] == 3
    assert c.get("/site/il/izmir").json()["ad"] == "İzmir" and c.get("/site/il/paris").status_code == 404 and c.get("/site/il/..%2f").status_code == 404
    f = c.get("/site/fiyatlar").json()
    assert set(f) >= {"firmalar", "guncel"}


def test_tarife(monkeypatch):
    class R:                                                   # küçük bellek içi Redis
        pass
    store = {}

    async def get(k):
        return store.get(k)

    async def put(k, v, ttl):
        store[k] = v
    sent = []

    async def ask(*_):
        return {"kaynaklar": [{"site": "a.com", "tarih": bugun, "ac": 10.99, "dc": 14.5}, {"site": "b.com", "tarih": bugun, "ac": 10.99, "dc": 14.5}]}

    async def send(t):
        sent.append(t)
    bugun = tarife.datetime.now(trip_cost.TR).date().isoformat()
    monkeypatch.setattr(tarife.cache, "get_json", get)
    monkeypatch.setattr(tarife.cache, "set_json", put)
    monkeypatch.setattr(tarife.cache, "client", lambda: R())
    monkeypatch.setattr(trip_cost, "_ask", ask)
    monkeypatch.setattr(tarife.slack, "send", send)
    ch = {"dcAvgTlKwh": 1, "operators": [{"name": "ZES", "acTlKwh": 10.99, "dcTlKwh": 12.99, "not": "eski"}, {"name": "Tesla", "dcTlKwh": 13.0}]}
    now = {"ac": 10.99, "dc": 12.99}
    assert asyncio.run(tarife.check("ZES", now)) == {"ac": "aynı", "dc": "bekletildi"} and not sent
    assert asyncio.run(tarife.apply(ch))["operators"][0]["dcTlKwh"] == 12.99
    assert asyncio.run(tarife.check("ZES", now))["dc"] == "değişti" and len(sent) == 1
    out = asyncio.run(tarife.apply(ch))
    assert out["operators"][0] == {"name": "ZES", "acTlKwh": 10.99, "dcTlKwh": 14.5, "tarih": bugun} and out["dcAvgTlKwh"] == 13.75
