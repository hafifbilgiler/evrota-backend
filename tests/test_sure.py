"""Şarj süresi: yavaş istasyonda enerji / güç, hızlıda aracın kendi süresi."""
import json

from app.route_planner import _charge_minutes

IONIQ6 = {"batteryKwh": 77.4, "dcMaxKw": 230, "dc10to80Min": 18}


def test_slow_station_follows_energy():
    assert 56 <= _charge_minutes(IONIQ6, 60, 10, 80) <= 62        # 54 kWh, 60 kW
    assert 27 <= _charge_minutes(IONIQ6, 120, 10, 80) <= 33


def test_fast_station_follows_car():
    assert 18 <= _charge_minutes(IONIQ6, 350, 10, 80) <= 20


def test_all_vehicles_close_to_physics():
    vs = json.load(open("data/vehicles.json", encoding="utf8"))
    vs = vs if isinstance(vs, list) else next(x for x in vs.values() if isinstance(x, list))
    for v in vs:
        if not v.get("dc10to80Min"):
            continue
        for kw in (50, 60, 90, 120, 180, 300):
            real = max(v["dc10to80Min"], v["batteryKwh"] * 0.7 * 1.07 / kw * 60)
            got = _charge_minutes(v, kw, 10, 80)
            assert real - 1 <= got <= real * 1.2 + 1, (v, kw, got, real)


def test_above_80_is_slower_and_monotonic():
    assert _charge_minutes(IONIQ6, 350, 80, 90) > _charge_minutes(IONIQ6, 350, 70, 80)
    assert _charge_minutes(IONIQ6, 60, 85, 90) < _charge_minutes(IONIQ6, 60, 80, 90)
