"""Gezilecek yerlerin konumu: önbellekten gelir, yoksa bir kez sorulur, bulunamazsa yer konumsuz kalır."""
import asyncio

from app import cache, config, rehber


def test_coords_added_and_cached(monkeypatch):
    store, calls = {}, []

    async def get_json(k):
        return store.get(k)

    async def set_json(k, v, ttl):
        store[k] = v
        assert ttl <= 30 * 86400

    class R:
        def __init__(self, ok):
            self.status_code = 200 if ok else 404

        def json(self):
            return {"location": {"latitude": 41.0, "longitude": 29.0}}

    class C:
        def __init__(self, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url, headers):
            assert headers["X-Goog-FieldMask"] == "location"
            calls.append(url)
            return R(not url.endswith("yok"))

    async def guide(name, wait=12.0):
        return {"sahne": "tarihi", "lezzet": [], "gez": [{"ad": "A", "not": "n", "placeId": "a"}, {"ad": "B", "not": "n", "placeId": "yok"}],
                "plan": {"iki": [{"saat": "10:00", "ad": "C", "not": "n", "placeId": "c"}]}}
    monkeypatch.setattr(cache, "get_json", get_json)
    monkeypatch.setattr(cache, "set_json", set_json)
    monkeypatch.setattr(rehber.httpx, "AsyncClient", C)
    monkeypatch.setattr(rehber, "rehber", guide)
    monkeypatch.setattr(config, "GOOGLE_PLACES_API_KEY", "x")
    free = asyncio.run(rehber.sehir("İstanbul", False))
    assert free["gez"][0]["lat"] == 41.0 and "lat" not in free["gez"][1] and "plan" not in free
    assert len(calls) == 2
    prem = asyncio.run(rehber.sehir("İstanbul", True))
    assert prem["plan"]["iki"][0]["lng"] == 29.0 and len(calls) == 3
