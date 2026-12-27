"""Araba yolları (OpenStreetMap): telefondaki harita arabayı yola oturtmak için çevresindeki karoları ister.

Dosyayı yol/hazirla.py üretir, ayrı bir imajla gelir (k8s/30-api.yaml, initContainer). Dosya yoksa uç 404 döner, uygulama ham konumla çalışır.
"""
import os
import sqlite3
import threading

DOSYA = os.getenv("YOL_DB", "/yol/yol.db")
BOS = b"[]"
_yerel = threading.local()


def _db():
    db = getattr(_yerel, "db", None)
    if db is None and os.path.exists(DOSYA):
        db = _yerel.db = sqlite3.connect(f"file:{DOSYA}?mode=ro&immutable=1", uri=True)
    return db


def karo(x: int, y: int) -> bytes | None:
    """gzip'li JSON. Dosya hiç yoksa None; karoda yol yoksa boş bytes."""
    db = _db()
    if db is None:
        return None
    r = db.execute("SELECT v FROM t WHERE k=?", (x * 65536 + y,)).fetchone()
    return r[0] if r else b""
