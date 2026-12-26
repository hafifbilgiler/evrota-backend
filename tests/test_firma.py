"""Rota planlarken firma tercihi: seçilen firma yetiyorsa yalnızca o, yetmiyorsa başka firma en az durakla girer."""
from app import route_planner as rp

V = {"batteryKwh": 77.0, "rangeWltp": 500, "dcMaxKw": 230, "dc10to80Min": 18}


def st(km, op, kw=180):
    return {"id": f"{op}{km}", "name": op, "operator": op, "routeKm": float(km), "detourKm": 0.2, "maxKw": kw, "connectors": [], "lat": 0, "lng": 0}


def plan(stations, total, prefs):
    e = lambda a, b: max(0.0, (b - a) / 3.5)          # %1 = 3,5 km
    return [s["operator"] for s, *_ in rp._optimal(V, stations, total, 80.0, 10.0, 20.0, 80.0, e, prefs=prefs) or []]


def test_other_firm_enters_only_when_needed():
    # 200. km'de ikisi de var, 380-460 arasında yalnızca Trugo var
    s = [st(200, "Trugo", 300), st(205, "ZES", 120), st(400, "Trugo", 300), st(560, "Trugo", 300), st(565, "ZES", 120)]
    free, zes = plan(s, 740, None), plan(s, 740, {"ZES"})
    assert free and "ZES" not in free                       # tercih yoksa hızlı olan seçilir
    assert zes.count("Trugo") == 1 and zes.count("ZES") == 2, zes


def test_only_chosen_firm_when_enough():
    s = [st(150, "Trugo", 300), st(200, "ZES", 120), st(210, "Trugo", 300)]
    assert set(plan(s, 380, {"ZES"})) == {"ZES"}
