import asyncio
import base64

import httpx
import pytest

from app import cache, config, ses

F = ["ZES", "Eşarj", "Trugo"]


def test_yalniz_bilinen_alanlar_gecer():
    assert ses.temizle('{"komut":"ucuz","firma":"zes","enAzKw":180,"git":true,"bos":false}', F) == \
        {"komut": "ucuz", "firma": "ZES", "enAzKw": 180, "git": True, "bos": False}
    assert ses.temizle('```json\n{"komut":"sil","firma":"Bilinmeyen","enAzKw":"çok","git":"evet"}\n```', F) == \
        {"komut": "yok", "firma": None, "enAzKw": None, "git": False, "bos": False}
    for bozuk in ("", "anlamadım", "[1]", '{"komut":["yakin"]}', '{"komut":'):
        assert ses.temizle(bozuk, F)["komut"] == "yok"


def test_ses_boyu():
    with pytest.raises(ses.SesHatasi):
        ses.coz("???")
    with pytest.raises(ses.SesHatasi):
        ses.coz(base64.b64encode(b"\0" * 100).decode())
    with pytest.raises(ses.SesHatasi):
        ses.coz(base64.b64encode(b"\0" * (ses.RATE * 2 * 10)).decode())
    assert len(ses.coz(base64.b64encode(b"\0" * 32001).decode())) == 32000


def test_wav_basligi():
    import io, wave
    w = wave.open(io.BytesIO(ses.wav(b"\1\2" * 1600)))
    assert (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) == (16000, 1, 2, 1600)


def test_model_cevabi(monkeypatch):
    async def bir(*a, **k):
        return 1
    monkeypatch.setattr(cache, "incr", bir)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "x")
    gelen = {}

    def cevap(req):
        import json
        gelen.update(json.loads(req.content))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"komut":"yakin","git":true,"bos":true}'}]}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(cevap)) as c:
            return await ses.anla(base64.b64encode(b"\0" * 32000).decode(), F, "d", c)
    assert asyncio.run(run()) == {"komut": "yakin", "firma": None, "enAzKw": None, "git": True, "bos": True}
    assert gelen["contents"][0]["parts"][0]["inlineData"]["mimeType"] == "audio/wav"


def test_govde_siniri():
    from fastapi.testclient import TestClient
    from app import main
    c = TestClient(main.app)
    buyuk = {"ses": "A" * 300_000}
    assert c.post("/arac/ses", json=buyuk).status_code != 413          # ses gider (burada kimlik istenir)
    assert c.post("/agent/chat", json=buyuk).status_code == 413
