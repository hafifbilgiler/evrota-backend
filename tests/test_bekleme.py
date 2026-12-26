import asyncio
import datetime as dt
import os

os.environ.setdefault("EVROTA_JWT_SECRET", "x" * 40)
import fakeredis.aioredis
import pytest

from app import bekleme, cache, slack, trip_cost


@pytest.fixture(autouse=True)
def redis(monkeypatch):
    monkeypatch.setattr(cache, "_client", fakeredis.aioredis.FakeRedis(decode_responses=True))
    bekleme._over.clear()


def test_dosya_tutarli():
    for k, f in bekleme.data().items():
        assert f["kaynak"].startswith("https://") and dt.date.fromisoformat(f["tarih"])
        for t in ("dc", "ac"):
            if f[t]:
                v = bekleme._view(k, t)
                assert f[t]["kademeler"][0][0] == v["ucretsizDk"] and v["sonra"] in v["kademeler"][0]["yazi"], (k, t)
                assert not set("→·≈") & set(str(v))


def test_ac_dc_ve_bilinmeyen():
    assert bekleme.for_station("ZES", "x")["ozet"] == "15 dk sonra 150 ₺"
    assert bekleme.for_station("Eşarj", "x", dc=False)["ozet"] == "15 dk sonra 100 ₺"
    assert bekleme.for_station("Voltrun", "x", dc=False)["ozet"] == "10 dk sonra dakikası 1,50 ₺"
    assert bekleme.for_station("Tesla", "x")["ucretsizDk"] == 5
    assert bekleme.for_station("Trugo", "Trugo Bolu") is None          # doğrulanmadı: rakam yok
    assert bekleme.for_station("Astor", "x") is None and bekleme.for_station("Aksa", "x", dc=False) is None
    assert bekleme.for_station("Diğer", "D-Charge Afyon")["firma"] == "D-Charge"
    assert bekleme.for_station("Diğer", "Zeshan Otel") is None and bekleme.for_station("Trugo", "ZES yanı") is None
    assert bekleme.for_station(None, None) is None


def _ask(monkeypatch, sure, tl, n=2):
    day = dt.date.today().isoformat()

    async def f(q, shape):
        return {"kaynaklar": [{"site": f"s{i}.com", "tarih": day, "dc_sure": sure, "dc_tl": tl, "ac_sure": sure, "ac_tl": tl} for i in range(n)]}
    monkeypatch.setattr(trip_cost, "_ask", f)


def test_aylik_kontrol(monkeypatch):
    sent = []

    async def send(t):
        sent.append(t)
        return True
    monkeypatch.setattr(slack, "send", send)
    monkeypatch.setitem(bekleme.data()["ZES"], "tarih", "2026-12-01")
    run = asyncio.run

    async def go():
        _ask(monkeypatch, 15, 150)
        assert (await bekleme.check("ZES"))["dc"] == "aynı"
        _ask(monkeypatch, 15, 200, n=1)                                # tek kaynak yetmez
        assert (await bekleme.check("ZES"))["dc"] == "bulunamadı"
        _ask(monkeypatch, 10, 200)
        assert (await bekleme.check("ZES"))["dc"] == "bekletildi" and not sent
        assert bekleme.for_station("ZES", "")["ozet"] == "15 dk sonra 150 ₺"
        assert (await bekleme.check("ZES"))["dc"] == "değişti" and len(sent) == 2
        v = bekleme.for_station("ZES", "")
        assert v["ozet"] == "10 dk sonra 200 ₺" and len(v["kademeler"]) == 1
        assert (await bekleme.check("ZES"))["dc"] == "aynı"
        bekleme._over.clear()
        await bekleme.load()                                           # yeniden başlatınca kaybolmaz
        assert bekleme.for_station("ZES", "")["ozet"] == "10 dk sonra 200 ₺"
    run(go())
