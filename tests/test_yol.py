import gzip
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "yol"))
import hazirla  # noqa: E402

from app import auth, main, yol  # noqa: E402


def test_karolara_bolunur():
    pts = [(41.0, 29.0), (41.0, 29.01), (41.0, 29.05), (41.001, 29.0501)]
    parca = list(hazirla.parcala(7, 1, pts))
    ks = [k for k, _ in parca]
    assert hazirla.karo(41.0, 29.0) in ks and hazirla.karo(41.001, 29.0501) in ks and len(set(ks)) == len(ks) >= 3
    ilk = dict(parca)[hazirla.karo(41.0, 29.0)]
    assert ilk[:4] == [7, 1, 41000000, 29000000] and ilk[4:6] == [0, 10000]


def test_etiketler():
    assert hazirla.uygun({"highway": "residential"}) and not hazirla.uygun({"highway": "footway"})
    assert not hazirla.uygun({"highway": "residential", "motor_vehicle": "no"})
    assert hazirla.tek_yon({"oneway": "yes"}) == 1 and hazirla.tek_yon({"oneway": "-1"}) == -1 and hazirla.tek_yon({"highway": "primary"}) == 0


def test_uc(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    f = tmp_path / "yol.db"
    db = sqlite3.connect(f)
    db.execute("CREATE TABLE t(k INTEGER PRIMARY KEY, v BLOB)")
    db.execute("INSERT INTO t VALUES(?,?)", (9500 * 65536 + 6100, gzip.compress(b"[[1,0,2,3,4,5]]")))
    db.commit(); db.close()
    main.app.dependency_overrides[auth.require_device] = lambda: "d"
    try:
        c = TestClient(main.app)
        monkeypatch.setattr(yol, "DOSYA", str(tmp_path / "yok.db"))
        assert c.get("/yol/9500/6100").status_code == 404
        monkeypatch.setattr(yol, "DOSYA", str(f))
        assert c.get("/yol/9500/6100").json() == [[1, 0, 2, 3, 4, 5]]
        assert c.get("/yol/9500/6101").json() == []
        assert c.get("/yol/99999/1").status_code == 404
    finally:
        main.app.dependency_overrides.clear()
