"""EVrota backend ayarları (hepsi ortam değişkeninden)."""
import os

GOOGLE_PLACES_API_KEY = os.getenv("GOOGLE_PLACES_API_KEY", "")
REDIS_URL = os.getenv("REDIS_URL", "redis://evrota-redis:6379/0")

STATIONS_CACHE_TTL = int(os.getenv("STATIONS_CACHE_TTL", "180"))       # doluluk verisi: 3 dk
STATIONS_STALE_TTL = int(os.getenv("STATIONS_STALE_TTL", "86400"))     # Google'a ulaşılamazsa son sonuç
DAILY_PLACES_CAP = int(os.getenv("DAILY_PLACES_CAP", "130"))           # günlük ucuz katalog çağrısı üst sınırı (ayda 5.000 ücretsiz)
DAILY_LIVE_CAP = int(os.getenv("DAILY_LIVE_CAP", "30"))                 # günlük soket/doluluk çağrısı üst sınırı (ayda 1.000 ücretsiz)

REPORT_TTL = int(os.getenv("REPORT_TTL", "21600"))                     # istasyon bildirimleri 6 saat geçerli
REPORTS_PER_DEVICE_HOUR = int(os.getenv("REPORTS_PER_DEVICE_HOUR", "20"))
CROWD_TTL = int(os.getenv("CROWD_TTL", "2700"))                 # sürücü doluluk bildirimi 45 dk geçerli
CROWD_MAX_DIST_M = int(os.getenv("CROWD_MAX_DIST_M", "400"))    # bildiren istasyona en fazla bu kadar uzak olabilir

DATA_DIR = os.getenv("DATA_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data"))
VEHICLES_FILE = os.getenv("VEHICLES_FILE", os.path.join(DATA_DIR, "vehicles.json"))
PRICES_FILE = os.getenv("PRICES_FILE", os.path.join(DATA_DIR, "prices.json"))
SHOP_FILE = os.getenv("SHOP_FILE", os.path.join(DATA_DIR, "shop.json"))   # mağaza: ConfigMap, kapalıysa "Yakında"

# ── Kimlik doğrulama ──
JWT_SECRET = os.getenv("EVROTA_JWT_SECRET", "")
TOKEN_TTL_DAYS = int(os.getenv("TOKEN_TTL_DAYS", "30"))
TOKENS_PER_IP_HOUR = int(os.getenv("TOKENS_PER_IP_HOUR", "10"))
REQUESTS_PER_MINUTE = int(os.getenv("REQUESTS_PER_MINUTE", "60"))
REQUESTS_PER_DAY = int(os.getenv("REQUESTS_PER_DAY", "2000"))
PLAY_INTEGRITY_REQUIRED = os.getenv("PLAY_INTEGRITY_REQUIRED", "false").lower() == "true"
MAX_BODY_BYTES = int(os.getenv("MAX_BODY_BYTES", "16384"))

# ── Haberler ──
NEWS_FEEDS_FILE = os.getenv("NEWS_FEEDS_FILE", os.path.join(DATA_DIR, "news_feeds.json"))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")            # asistan + araç değerlendirmesi
NEWS_GEMINI_MODEL = os.getenv("NEWS_GEMINI_MODEL", GEMINI_MODEL)          # haber özetleme (ucuz model varsa env ile)
GEMINI_THINKING_LEVEL = os.getenv("GEMINI_THINKING_LEVEL", "low")
# Asistan için ayrı (hızlı) model; hata verirse GEMINI_MODEL ile tekrar denenir
AGENT_GEMINI_MODEL = os.getenv("AGENT_GEMINI_MODEL", "") or GEMINI_MODEL
AGENT_THINKING_LEVEL = os.getenv("AGENT_THINKING_LEVEL", "") or GEMINI_THINKING_LEVEL
# Ücretsiz Premium verilen Google hesapları (Play inceleme hesabı, ekip). Virgülle; k8s secret: PREMIUM_COMP_EMAILS
# Izgara tarama (çember içindeki tüm istasyonlar, katalog PostgreSQL'de). Kapatmak için STATIONS_GRID=false
STATIONS_GRID = os.getenv("STATIONS_GRID", "true").lower() == "true"
GRID_REQ_BUDGET = int(os.getenv("GRID_REQ_BUDGET", "12"))      # bir istekte beklenen en fazla Google çağrısı
GRID_REQ_TIMEOUT = float(os.getenv("GRID_REQ_TIMEOUT", "6"))  # bir istekte taramaya ayrılan en fazla süre (sn); kalanı arka planda
GRID_SPLIT_NEAR_M = int(os.getenv("GRID_SPLIT_NEAR_M", "6000"))  # bu mesafeden uzak hücreler bölünmez (maliyet)
GRID_BG_PER_MIN = int(os.getenv("GRID_BG_PER_MIN", "30"))      # arka plan taraması, dakikada en fazla çağrı
GRID_AVAIL_TTL = int(os.getenv("GRID_AVAIL_TTL", "900"))       # yakın hücrelerde doluluk yenileme aralığı (sn)
GRID_CONN_NEAR_M = int(os.getenv("GRID_CONN_NEAR_M", "5000"))  # bu yarıçapta soket/kW bilgisi yoksa bir kez alınır
GRID_LOC_DAYS = int(os.getenv("GRID_LOC_DAYS", "30"))           # katalog (konum) ve soket bilgisi geçerlilik süresi (gün)
GRID_AVAIL_NEAR_M = int(os.getenv("GRID_AVAIL_NEAR_M", "1500"))  # doluluğu canlı tutulan yarıçap (m)
# EPDK resmi katalog (ücretsiz): doluysa Google sadece yakın istasyonların canlı doluluğu için kullanılır
EPDK_CATALOG = os.getenv("EPDK_CATALOG", "true").lower() == "true"
# Slack: yorum bildirimleri ve (sonraki sürümde) canlı destek yönlendirmeleri. Boşsa Slack'e gönderilmez.
SLACK_SUPPORT_WEBHOOK = os.getenv("SLACK_SUPPORT_WEBHOOK", "")
# Slack iki yönlü destek (Socket Mode): kayıt bot olarak yazılır, konu içinden cevap kullanıcıya gider
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
SLACK_APP_TOKEN = os.getenv("SLACK_APP_TOKEN", "")
SLACK_SUPPORT_CHANNEL = os.getenv("SLACK_SUPPORT_CHANNEL", "")
COMMENT_HIDE_REPORTS = int(os.getenv("COMMENT_HIDE_REPORTS", "3"))      # bu kadar farklı kişi bildirirse yorum gizlenir
PREMIUM_COMP_EMAILS = {e.strip().lower() for e in os.getenv("PREMIUM_COMP_EMAILS", "").split(",") if e.strip()}
AGENT_WEB_PER_DEVICE = int(os.getenv("AGENT_WEB_PER_DEVICE", "10"))   # asistanın günlük internet araması (cihaz başına)
AGENT_WEB_DAILY = int(os.getenv("AGENT_WEB_DAILY", "500"))             # tüm kullanıcılar, günlük üst sınır (maliyet koruması)         # Gemini 3: minimal | low | medium | high


def gemini_config(model: str, temperature: float, max_tokens: int, json_mode: bool = False) -> dict:
    """
    Model sürümüne göre generationConfig.
    Gemini 2.x: thinkingBudget=0 (düşünme kapalı). Gemini 3+: thinkingLevel (env) ve
    sıcaklık varsayılan bırakılır (Google, Gemini 3'te sıcaklığı düşürmemeyi öneriyor).
    """
    cfg: dict = {"maxOutputTokens": max_tokens}
    if json_mode:
        cfg["responseMimeType"] = "application/json"
    if model.startswith("gemini-2"):
        cfg["temperature"] = temperature
        cfg["thinkingConfig"] = {"thinkingBudget": 0}
    else:
        cfg["thinkingConfig"] = {"thinkingLevel": GEMINI_THINKING_LEVEL}
    return cfg
SES_PER_DEVICE = int(os.getenv("SES_PER_DEVICE", "60"))              # arabada sesli komut, cihaz başına günlük
SES_DAILY = int(os.getenv("SES_DAILY", "1500"))                     # tüm kullanıcılar, günlük üst sınır (maliyet koruması)
NEWS_MAX_PER_RUN = int(os.getenv("NEWS_MAX_PER_RUN", "60"))
# PostgreSQL (kalıcı veri: profil, şarj kayıtları)
DB_HOST = os.getenv("DB_HOST", "evrota-postgres")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_USER = os.getenv("DB_USER", "evrota")
DB_NAME = os.getenv("DB_NAME", "evrota")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
# Canlı fiyatlar (app/trip_cost.py): akaryakıt günde bir, köprü haftada bir, uçak bileti şehir çifti sorulunca
LIVE_PRICES = os.getenv("LIVE_PRICES", "true").lower() == "true"
PRICE_GEMINI_MODEL = os.getenv("PRICE_GEMINI_MODEL", "") or GEMINI_MODEL
FLIGHT_DAILY_CAP = int(os.getenv("FLIGHT_DAILY_CAP", "25"))        # günlük yeni bilet araması (Google araması ayda 5.000 ücretsiz)
FLIGHT_TTL = int(os.getenv("FLIGHT_TTL", "172800"))                # bilet fiyatı 2 gün herkese önbellekten
FLIGHT_WAIT = float(os.getenv("FLIGHT_WAIT", "12"))                # uygulama en fazla bu kadar bekler (sn)
# Mola Rehberi (app/rehber.py): durak çevresindeki yerler. Harcanan her arama ertesi günkü katalog sınırından düşülür (app/grid.py),
# ayda 5.000 ücretsiz çağrı aşılmaz. Google yer adlarını uzun süre saklamaya izin vermiyor: kısa önbellek.
MOLA_DAILY_CAP = int(os.getenv("MOLA_DAILY_CAP", "20"))
MOLA_TTL = int(os.getenv("MOLA_TTL", "86400"))
# Varış Rehberi: şehir başına mevsimde bir kez üretilir (2 kısa Gemini çağrısı); günde en fazla bu kadar yeni şehir
GUIDE_GEMINI_MODEL = os.getenv("GUIDE_GEMINI_MODEL", "") or GEMINI_MODEL
GUIDE_DAILY_CAP = int(os.getenv("GUIDE_DAILY_CAP", "40"))
# Rota planlayıcı (Routes API + rota üzerinde istasyon araması); yoksa Places anahtarı denenir
ROUTES_KEY = os.getenv("GOOGLE_ROUTES_API_KEY", "") or os.getenv("GOOGLE_PLACES_API_KEY", "")
ROUTE_DAILY_LIMIT = int(os.getenv("ROUTE_DAILY_LIMIT", "15"))
# Google ile giriş: Google Cloud'daki "Web application" OAuth istemci kimliği (gizli değil)
GOOGLE_WEB_CLIENT_ID = os.getenv("GOOGLE_WEB_CLIENT_ID", "")
PROFILE_ANALYSIS_DAILY = int(os.getenv("PROFILE_ANALYSIS_DAILY", "3"))   # cihaz başına günlük AI profil analizi

# AI asistan (POST /agent/chat)
AGENT_DAILY_LIMIT = int(os.getenv("AGENT_DAILY_LIMIT", "30"))     # cihaz başına günlük mesaj
AGENT_TOTAL_TIMEOUT = int(os.getenv("AGENT_TOTAL_TIMEOUT", "42"))  # bir cevabın toplam süresi (uygulama 50 sn bekler)
AGENT_MAX_CHARS = int(os.getenv("AGENT_MAX_CHARS", "800"))        # mesaj başına karakter
# Asistan sağlayıcı sırası: ilk çalışan kullanılır, hata/kredi bitti olursa sıradakine geçer
AGENT_PROVIDER = os.getenv("AGENT_PROVIDER", "gemini")   # "gemini" | "deepinfra" | yedekli: "gemini,deepinfra"
DEEPINFRA_API_KEY = os.getenv("DEEPINFRA_API_KEY", "")
DEEPINFRA_BASE_URL = os.getenv("DEEPINFRA_BASE_URL", "https://api.deepinfra.com/v1/openai")
DEEPINFRA_MODEL = os.getenv("DEEPINFRA_MODEL", "deepseek-ai/DeepSeek-V4-Flash-0731")
# Bildirimler (Firebase Cloud Messaging) ve "boşalınca haber ver"
FIREBASE_SA_FILE = os.getenv("FIREBASE_SA_FILE", "/secrets/firebase/sa.json")
WATCH_TTL = int(os.getenv("WATCH_TTL", "7200"))                    # takip 2 saat geçerli
WATCH_INTERVAL = int(os.getenv("WATCH_INTERVAL", "180"))           # 3 dakikada bir kontrol
WATCH_MAX_PER_OWNER = int(os.getenv("WATCH_MAX_PER_OWNER", "3"))
WATCH_CHECKS_DAILY = int(os.getenv("WATCH_CHECKS_DAILY", "30"))    # günlük Google detay sorgusu üst sınırı (ayda 1.000 ücretsiz)
ROUTE_SEARCH_DAILY = int(os.getenv("ROUTE_SEARCH_DAILY", "30"))    # günlük Google rota boyu istasyon araması (ayda 1.000 ücretsiz)
# Premium (Google Play aboneliği) — satın alma sunucuda Play Developer API ile doğrulanır
PLAY_PACKAGE = os.getenv("PLAY_PACKAGE", "com.evrota.app")
PREMIUM_PRODUCT = os.getenv("PREMIUM_PRODUCT", "evrota_premium")
AGENT_DAILY_LIMIT_PREMIUM = int(os.getenv("AGENT_DAILY_LIMIT_PREMIUM", "200"))       # adil kullanım üst sınırı
ROUTE_DAILY_LIMIT_PREMIUM = int(os.getenv("ROUTE_DAILY_LIMIT_PREMIUM", "100"))
PROFILE_ANALYSIS_DAILY_PREMIUM = int(os.getenv("PROFILE_ANALYSIS_DAILY_PREMIUM", "10"))
ALERT_INTERVAL = int(os.getenv("ALERT_INTERVAL", "600"))              # premium favori/fiyat alarmları: 10 dk
# Lansman kampanyası: ilk N premium üyeye markasına özel kupa (0 = kapalı)
CAMPAIGN_LIMIT = int(os.getenv("CAMPAIGN_LIMIT", "10"))
CAMPAIGN_ALLOW_TEST = os.getenv("CAMPAIGN_ALLOW_TEST", "false").lower() == "true"   # sadece test için
