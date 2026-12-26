"""
Anonim kullanım sayımı: hangi ekran kaç kez açıldı, asistan kaç kez hata verdi gibi günlük TOPLAMLAR.

Kimin yaptığı tutulmaz: cihaz, hesap, konum ya da IP kaydedilmez, sadece olay adı ve sayısı toplanır.
Redis: use:{YYYYMMDD}  hash  olay -> sayı   (USAGE_KEEP_DAYS gün saklanır)

Rapor (ana sunucuda):
  kubectl -n evrota exec deploy/evrota-api -- python -m app.usage 7
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone

from . import cache

KEEP_DAYS = 120
MAX_PER_EVENT = 200          # tek gönderimde bir olay için kabul edilen en yüksek sayı
TR = timezone(timedelta(hours=3))

EVENTS = {
    "ilk_acilis": "İlk açılış",
    "gunluk": "O gün açan telefon",
    "sekme_sarj": "Şarj sekmesi", "sekme_rota": "Rota sekmesi", "sekme_asistan": "Asistan sekmesi",
    "sekme_kesfet": "Keşfet sekmesi", "sekme_ben": "Ben sekmesi",
    "yol_tarifi": "Yol tarifi açma", "favori": "Favoriye ekleme",
    "masraf_gor": "Yol masrafını açma", "masraf_paylas": "Yol masrafını paylaşma",
    "bekleme_gor": "Bekleme ücretini açma", "arac_cektim": "Aracı çektim düğmesi",
    "mola_gor": "Mola Rehberini açma", "mola_premium": "Mola Rehberi Premium düğmesi",
    "varis_gor": "Varış Rehberini açma", "varis_premium": "Varış Rehberi Premium düğmesi",
    "bingo_gor": "Yol Bingosunu açma", "bingo_paylas": "Bingo kartını paylaşma",
    "rota_plan": "Rota planlama", "rota_hata": "Rota hatası", "rota_paylas": "Rota paylaşma",
    "asistan_soru": "Asistana soru", "asistan_hata": "Asistan hatası", "asistan_sure": "Asistan zaman aşımı",
    "asistan_ses": "Sesli soru", "asistan_durdur": "Asistanı durdurma",
    "doluluk_bildir": "Doluluk bildirimi", "yedek_ist": "Yedek istasyon seçme",
    "premium_gor": "Premium kartını görme", "giris": "Google ile giriş",
}


async def add(events: dict) -> int:
    r = cache.client()
    if r is None:
        return 0
    good = {k: min(int(v), MAX_PER_EVENT) for k, v in events.items() if k in EVENTS and int(v) > 0}
    if not good:
        return 0
    key = "use:" + datetime.now(TR).strftime("%Y%m%d")
    pipe = r.pipeline(transaction=False)
    for k, v in good.items():
        pipe.hincrby(key, k, v)
    pipe.expire(key, KEEP_DAYS * 86400)
    await pipe.execute()
    return len(good)


async def report(days: int) -> str:
    r = cache.client()
    if r is None:
        return "Redis'e bağlanılamadı"
    today = datetime.now(TR)
    ds = [today - timedelta(days=i) for i in range(days - 1, -1, -1)]
    rows = [await r.hgetall("use:" + d.strftime("%Y%m%d")) for d in ds]
    out = [f"{'':24}" + "".join(f"{d.strftime('%d.%m'):>7}" for d in ds) + f"{'Toplam':>9}"]
    for k, label in EVENTS.items():
        v = [int(x.get(k, 0)) for x in rows]
        out.append(f"{label:24}" + "".join(f"{n:>7}" for n in v) + f"{sum(v):>9}")
    return "\n".join(out)


async def _main() -> None:
    days = max(1, min(31, int(sys.argv[1]))) if len(sys.argv) > 1 else 7
    await cache.connect()
    print(await report(days))
    await cache.close()


if __name__ == "__main__":
    asyncio.run(_main())
