"""
Namaz vakitleri (astronomik hesap, internet gerekmez). Diyanet'in yöntemine yakın:
imsak güneş 18 derece altında, yatsı 17 derece, ikindi gölge boyu 1 (asr-ı evvel), temkinler
(güneş -7, öğle +5, ikindi +4, akşam +7 dk). Rota molası planı için; birkaç dakikalık sapma olabilir.
Dönen değerler: yerel saatte (Türkiye, UTC+3) gece yarısından itibaren dakika.
"""
import math
from datetime import date

TZ = 3.0
TEMKIN = {"gunes": -7, "ogle": 5, "ikindi": 4, "aksam": 7}
NAMES = {"sabah": "Sabah namazı", "ogle": "Öğle namazı", "ikindi": "İkindi namazı",
         "aksam": "Akşam namazı", "yatsi": "Yatsı namazı"}


def _dsin(d): return math.sin(math.radians(d))
def _dcos(d): return math.cos(math.radians(d))
def _dacos(x): return math.degrees(math.acos(max(-1.0, min(1.0, x))))
def _darctan2(y, x): return math.degrees(math.atan2(y, x))
def _fix(a, b): return a - b * math.floor(a / b)


def _julian(d: date) -> float:
    y, m, day = d.year, d.month, d.day
    if m <= 2:
        y -= 1; m += 12
    a = math.floor(y / 100); b = 2 - a + math.floor(a / 4)
    return math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1)) + day + b - 1524.5


def _sun(jd: float):
    """Güneşin dik açısı (declination) ve zaman denklemi (saat)."""
    D = jd - 2451545.0
    g = _fix(357.529 + 0.98560028 * D, 360)
    q = _fix(280.459 + 0.98564736 * D, 360)
    L = _fix(q + 1.915 * _dsin(g) + 0.020 * _dsin(2 * g), 360)
    e = 23.439 - 0.00000036 * D
    ra = _darctan2(_dcos(e) * _dsin(L), _dcos(L)) / 15.0
    decl = math.degrees(math.asin(_dsin(e) * _dsin(L)))
    eqt = q / 15.0 - _fix(ra, 24)
    return decl, eqt


def times(lat: float, lng: float, d: date) -> dict:
    jd = _julian(d) - lng / (15 * 24.0) + 0.5     # yerel öğle civarı
    decl, eqt = _sun(jd)
    noon = 12 + TZ - lng / 15.0 - eqt

    def t(angle: float) -> float:
        return _dacos((-_dsin(angle) - _dsin(decl) * _dsin(lat)) / (_dcos(decl) * _dcos(lat))) / 15.0

    asr_angle = -math.degrees(math.atan(1.0 / (1 + math.tan(math.radians(abs(lat - decl))))))
    out = {
        "imsak": noon - t(18),
        "gunes": noon - t(0.833),
        "ogle": noon,
        "ikindi": noon + t(asr_angle),
        "aksam": noon + t(0.833),
        "yatsi": noon + t(17),
    }
    return {k: round(v * 60 + TEMKIN.get(k, 0)) for k, v in out.items()}
