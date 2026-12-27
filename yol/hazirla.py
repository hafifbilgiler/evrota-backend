"""OpenStreetMap'ten Türkiye'nin araba yolları: haritadaki arabayı yola oturtmak için.

Kullanım (ev sunucusu): python hazirla.py turkey.osm.pbf yol.db
Çıktı: SQLite, t(k INTEGER PRIMARY KEY, v BLOB). k = x*65536+y (z14 karo), v = gzip JSON.
JSON: [[yolNo, tekYön, enlem0, boylam0, dEnlem, dBoylam, ...], ...]  sayılar 1e-6 derece, farklar bir önceki noktaya göre.
tekYön: 0 iki yön, 1 çizim yönünde, -1 ters. Veri © OpenStreetMap katkıcıları (ODbL).
"""
import gzip
import json
import math
import sqlite3
import sys
from collections import defaultdict

Z = 14
YOLLAR = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link", "tertiary",
          "tertiary_link", "unclassified", "residential", "living_street", "service", "road"}
KAPALI = {"no", "private"}


def karo(lat, lng):
    n = 1 << Z
    x = int((lng + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return x, y


def tek_yon(tags):
    o = tags.get("oneway", "")
    if o in ("yes", "1", "true"):
        return 1
    if o in ("-1", "reverse"):
        return -1
    return 1 if tags.get("junction") == "roundabout" or tags.get("highway") == "motorway" and o != "no" else 0


def uygun(tags):
    h = tags.get("highway")
    if h not in YOLLAR or tags.get("area") == "yes":
        return False
    if h == "service" and tags.get("service") == "drive-through":
        return False
    return not (tags.get("motor_vehicle") in KAPALI and h != "service")


def parcala(yol, yon, pts):
    """Yolu karolara böler: her parça, karoya değen art arda çizgiler. pts: [(enlem, boylam)]"""
    acik = {}
    for a, b in zip(pts, pts[1:]):
        (x0, y0), (x1, y1) = karo(*a), karo(*b)
        degen = {(x, y) for x in range(min(x0, x1), max(x0, x1) + 1) for y in range(min(y0, y1), max(y0, y1) + 1)}
        if len(degen) > 64:
            degen = {(x0, y0), (x1, y1)}
        for k in list(acik):
            if k not in degen:
                yield k, sikistir(yol, yon, acik.pop(k))
        for k in degen:
            acik.setdefault(k, [a]).append(b)
    for k, p in acik.items():
        yield k, sikistir(yol, yon, p)


def sikistir(yol, yon, p):
    q = [(round(a * 1e6), round(b * 1e6)) for a, b in p]
    out = [yol, yon, q[0][0], q[0][1]]
    for (a0, b0), (a1, b1) in zip(q, q[1:]):
        out += [a1 - a0, b1 - b0]
    return out


def main(src, dst):
    import osmium
    kova = defaultdict(list)
    say = nokta = 0
    fp = osmium.FileProcessor(src).with_locations(storage="flex_mem").with_filter(osmium.filter.KeyFilter("highway"))
    for w in fp:
        if not w.is_way() or not uygun(w.tags):
            continue
        pts = [(n.lat, n.lon) for n in w.nodes if n.location.valid()]
        if len(pts) < 2:
            continue
        say += 1
        nokta += len(pts)
        for k, v in parcala(w.id % 2_000_000_000, tek_yon(w.tags), pts):
            kova[k].append(json.dumps(v, separators=(",", ":")))
    print("yol", say, "nokta", nokta, "karo", len(kova), flush=True)
    db = sqlite3.connect(dst)
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("DROP TABLE IF EXISTS t")
    db.execute("CREATE TABLE t(k INTEGER PRIMARY KEY, v BLOB NOT NULL)")
    boy = []
    for (x, y), v in kova.items():
        z = gzip.compress(("[" + ",".join(v) + "]").encode(), 9, mtime=0)
        boy.append(len(z))
        db.execute("INSERT INTO t VALUES(?,?)", (x * 65536 + y, z))
    db.commit()
    db.execute("VACUUM")
    db.close()
    boy.sort()
    print("toplam MB", sum(boy) // 1_000_000, "ortanca KB", boy[len(boy) // 2] / 1000, "en buyuk KB", boy[-1] / 1000)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
