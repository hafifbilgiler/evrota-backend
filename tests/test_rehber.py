"""Mola ve Varış Rehberi: süre kuralı, Premium kilidi, il bulma, doğrulanmayan yerin elenmesi."""
import asyncio

import pytest

from app import cache, config, iller, rehber


class FakeRedis:
    def __init__(self):
        self.d = {}

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.d:
            return None
        self.d[k] = v
        return True

    async def expire(self, k, ttl):
        return True

    async def setex(self, k, ttl, v):
        self.d[k] = v


@pytest.fixture
def redis(monkeypatch):
    r = FakeRedis()
    monkeypatch.setattr(cache, "_client", r)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "x")
    monkeypatch.setattr(config, "GOOGLE_PLACES_API_KEY", "x")
    return r


def test_time_rule():
    assert rehber.walk_min(0) == 1 and rehber.walk_min(300) == 6
    assert rehber.fits("yemek", 24, 4) == 16
    assert rehber.fits("yemek", 24, 5) is None and rehber.fits("kahve", 24, 5) == 14


def test_free_user_gets_no_locked_name():
    f = [{"k": "kahve", "ad": f"Gizli {i}", "tur": "Kafe", "yuruDk": 2, "lat": 1, "lng": 1, "harita": ""} for i in range(3)]
    out, locked = rehber.split(f, 30, premium=False)
    assert [p["ad"] for p in out["kahve"]] == ["Gizli 0"] and locked["kahve"] == [2, 2]
    out, locked = rehber.split(f, 30, premium=True)
    assert len(out["kahve"]) == 3 and not any(locked.values())


def test_province():
    assert iller.canonical("SANLIURFA") == "Şanlıurfa" and iller.canonical("Paris") is None
    assert iller.at(39.42, 29.98) == "Kütahya" and iller.at(36.8841, 30.7056) == "Antalya"
    assert iller.from_address("Cumhuriyet Mah., 43300 Tavşanlı/Kütahya, Türkiye") == "Kütahya"
    assert rehber.guide_name("Muğla", 37.03, 27.43) == "Bodrum" and rehber.guide_name("Muğla", 37.21, 28.36) == "Muğla"
    assert all(iller.distance_km(i, a, b) <= 5 for i, a, b, _ in rehber.TATIL.values())


ROW = lambda h, ad: {"saat": h, "ad": ad, "not": f"{ad} için kısa ve güzel bir not"}
GEMINI = {"sahne": "deniz",
          "lezzet": [{"ad": a, "not": "Tahinli sosuyla meşhur bir tabak", "tur": "sebze"} for a in ("Piyaz", "Adana kebabı", "Serpme börek", "Yanık dondurma")],
          "gez": [{"ad": a, "not": "Taş sokaklarda uzun bir yürüyüş"} for a in ("Kaleiçi", "Uydurma Kale", "Düden Şelalesi", "Perge")],
          "plan": {"cocuklu": [ROW("10:00", "Kaleiçi"), ROW("12:00", "Uydurma Kale"), ROW("14:00", "Düden Şelalesi"), ROW("17:00", "Perge")],
                   "iki": [ROW("10:00", "Kaleiçi"), ROW("14:00", "Alanya Kalesi"), ROW("17:00", "Perge")],
                   "doga": [{"saat": "10:00", "ad": "Perge", "not": "Giriş 200 TL"}]}}
POS = {"kaleici": (36.884, 30.705), "duden selalesi": (36.96, 30.727), "perge": (36.96, 30.854), "alanya kalesi": (36.53, 31.99)}


def run(redis, monkeypatch, premium, wrong=("Adana kebabı",)):
    asked = []

    async def ask(prompt, tokens):
        asked.append(prompt)
        return {"yanlis": list(wrong)} if "yanlis" in prompt else GEMINI

    async def find(client, n, yer, il):
        p = POS.get(iller.norm(n))
        return {"id": iller.norm(n), "lat": p[0], "lng": p[1]} if p else None
    monkeypatch.setattr(rehber, "_ask", ask)
    monkeypatch.setattr(rehber, "_find", find)
    return asyncio.run(rehber.sehir("Antalya", premium)), asked


def test_guide_keeps_only_verified(redis, monkeypatch):
    d, asked = run(redis, monkeypatch, True)
    assert d["durum"] == "hazir" and len(asked) == 2
    assert [x["ad"] for x in d["lezzet"]] == ["Piyaz", "Serpme börek", "Yanık dondurma"]
    assert [x["ad"] for x in d["gez"]] == ["Kaleiçi", "Düden Şelalesi", "Perge"]
    assert [x["ad"] for x in d["plan"]["cocuklu"]] == ["Kaleiçi", "Düden Şelalesi", "Perge"]
    assert set(d["plan"]) == {"cocuklu"}                    # 130 km uzaktaki yer ve fiyatlı not günü düşürür
    _, asked = run(redis, monkeypatch, True)
    assert not asked                                        # ikinci kişi önbellekten alır


def test_free_user_gets_no_plan(redis, monkeypatch):
    d, _ = run(redis, monkeypatch, False)
    assert d["planKilitli"] and "plan" not in d and d["planlar"] == ["cocuklu"] and len(d["lezzet"]) == 3


def test_not_enough_verified_is_not_published(redis, monkeypatch):
    d, _ = run(redis, monkeypatch, True, wrong=("Adana kebabı", "Piyaz"))
    assert d["durum"] == "yok" and not any(k.startswith(rehber._key("Antalya", "")) for k in redis.d)
    assert asyncio.run(rehber.sehir("Paris", True)) is None


def test_closed_place_is_dropped(monkeypatch):
    class Res:
        status_code, text = 200, ""

        def __init__(self, d):
            self.d = d

        def json(self):
            return self.d

    class Client:
        def __init__(self, status):
            self.status = status

        async def post(self, *a, **k):
            return Res({"places": [{"id": "p1"}]})

        async def get(self, *a, **k):
            assert "businessStatus" in k["headers"]["X-Goog-FieldMask"]
            return Res({"location": {"latitude": 36.884, "longitude": 30.705}, "types": ["museum"], **({"businessStatus": self.status} if self.status else {})})
    find = lambda s: asyncio.run(rehber._find(Client(s), "Müze", "Antalya", "Antalya"))
    assert find("CLOSED_PERMANENTLY") is None and find("CLOSED_TEMPORARILY") is None
    assert find("OPERATIONAL")["id"] == "p1" and find(None)["id"] == "p1"        # kale, şelale gibi yerlerde durum gelmeyebilir
    assert not rehber._ok({"ad": "Antalya Müzesi", "not": "Roma heykellerini gör"}, set())
