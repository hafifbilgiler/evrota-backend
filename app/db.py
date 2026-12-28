"""
PostgreSQL (kalıcı veri). DB_PASSWORD yoksa veritabanı kapalı kalır, API yine çalışır
(profil uçları 503 döner). Tablolar açılışta oluşturulur (IF NOT EXISTS).
"""
import json
import logging
from typing import Any, Optional

from . import config

log = logging.getLogger("evrota.db")
_pool = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    device_id   TEXT PRIMARY KEY,
    data        JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS charge_sessions (
    device_id   TEXT NOT NULL,
    id          TEXT NOT NULL,
    data        JSONB NOT NULL,
    charged_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (device_id, id)
);
CREATE INDEX IF NOT EXISTS charge_sessions_dev_time ON charge_sessions (device_id, charged_at DESC);
-- Google hesapları (device_id sütunları "sahip" olarak kullanılır: cihaz kimliği ya da "u:<id>")
CREATE TABLE IF NOT EXISTS users (
    id          TEXT PRIMARY KEY,
    google_sub  TEXT UNIQUE NOT NULL,
    email       TEXT NOT NULL,
    name        TEXT,
    picture     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS refresh_tokens (
    hash        TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_id   TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used   TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- İstasyon puanları (kişi başına istasyon başına 1 puan; güncellenebilir)
CREATE TABLE IF NOT EXISTS station_ratings (
    station_id  TEXT NOT NULL,
    owner       TEXT NOT NULL,
    stars       SMALLINT NOT NULL CHECK (stars BETWEEN 1 AND 5),
    tags        TEXT[] NOT NULL DEFAULT '{}',
    comment     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (station_id, owner)
);
CREATE INDEX IF NOT EXISTS station_ratings_station ON station_ratings (station_id, created_at DESC);
-- İstasyon kataloğu: Google'dan gelen her istasyon burada birikir (konum kalıcı, doluluk son bilinen).
-- Geniş/yoğun bölgelerde Google'ın 20'lik sınırına takılmadan "çember içindeki tüm istasyonlar" buradan gelir.
CREATE TABLE IF NOT EXISTS stations (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    operator    TEXT NOT NULL,
    address     TEXT NOT NULL DEFAULT '',
    lat         DOUBLE PRECISION NOT NULL,
    lng         DOUBLE PRECISION NOT NULL,
    connectors  JSONB NOT NULL DEFAULT '[]',
    total       INTEGER NOT NULL DEFAULT 0,
    available   INTEGER,
    max_kw      INTEGER NOT NULL DEFAULT 0,
    updated     BIGINT,
    rating      DOUBLE PRECISION,
    rating_n    INTEGER NOT NULL DEFAULT 0,
    maps_uri    TEXT,
    first_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS stations_latlng ON stations (lat, lng);
-- Yorum bildirimleri (Google Play kullanıcı içeriği politikası). Yorum: istasyon + yazan sahibin satırı.
CREATE TABLE IF NOT EXISTS rating_reports (
    station_id  TEXT NOT NULL,
    author      TEXT NOT NULL,
    reporter    TEXT NOT NULL,
    reason      TEXT NOT NULL,
    comment     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (station_id, author, reporter)
);
-- Favoriler, ayarlar gibi küçük kullanıcı verileri
CREATE TABLE IF NOT EXISTS user_data (
    owner       TEXT NOT NULL,
    k           TEXT NOT NULL,
    data        JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner, k)
);
-- Bildirim anahtarları (FCM). Sahip: cihaz kimliği ya da "u:<id>"; bir sahibin birden fazla telefonu olabilir.
CREATE TABLE IF NOT EXISTS push_tokens (
    token       TEXT PRIMARY KEY,
    owner       TEXT NOT NULL,
    prefs       JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS push_tokens_owner ON push_tokens (owner);
-- Premium abonelikler (Google Play satın alma anahtarı; sunucuda doğrulanır)
CREATE TABLE IF NOT EXISTS premium_subs (
    purchase_token TEXT PRIMARY KEY,
    owner       TEXT NOT NULL,
    product     TEXT NOT NULL,
    state       TEXT NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL,
    test        BOOLEAN NOT NULL DEFAULT false,
    checked_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS premium_subs_owner ON premium_subs (owner, expires_at DESC);
-- Destek kayıtları (uygulama içi destek formu: istek, şikayet, öneri, arıza, eksik istasyon).
-- ai: Serkan'ın AI asistanının değerlendirmesi (özet, öncelik, önerilen cevap); reply: kullanıcıya verilen cevap.
CREATE TABLE IF NOT EXISTS support_tickets (
    id          BIGSERIAL PRIMARY KEY,
    owner       TEXT NOT NULL,
    category    TEXT NOT NULL,
    message     TEXT NOT NULL,
    contact     TEXT,
    station     TEXT,
    lat         DOUBLE PRECISION,
    lng         DOUBLE PRECISION,
    app_version TEXT,
    device      TEXT,
    status      TEXT NOT NULL DEFAULT 'new',
    ai          JSONB,
    reply       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS support_tickets_owner ON support_tickets (owner, created_at DESC);
CREATE INDEX IF NOT EXISTS support_tickets_status ON support_tickets (status, created_at);
ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS slack_ts TEXT;
CREATE INDEX IF NOT EXISTS support_tickets_slack ON support_tickets (slack_ts);
-- EPDK (Şarj@TR) resmi istasyon kataloğu: her gece yenilenir; aynı işletmecinin aynı noktadaki üniteleri tek saha.
-- Varış Rehberi: Gemini'nin yazdığı, haritada doğrulanan şehir rehberleri (app/rehber.py)
CREATE TABLE IF NOT EXISTS city_guides (
    name        TEXT NOT NULL,
    season      TEXT NOT NULL,
    data        JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (name, season)
);
CREATE TABLE IF NOT EXISTS epdk_sites (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    operator    TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    address     TEXT NOT NULL DEFAULT '',
    lat         DOUBLE PRECISION NOT NULL,
    lng         DOUBLE PRECISION NOT NULL,
    connectors  JSONB NOT NULL DEFAULT '[]',
    total       INTEGER NOT NULL DEFAULT 0,
    max_kw      INTEGER NOT NULL DEFAULT 0,
    green       BOOLEAN NOT NULL DEFAULT false,
    units       INTEGER NOT NULL DEFAULT 1,
    seen_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS epdk_sites_latlng ON epdk_sites (lat, lng);
ALTER TABLE epdk_sites ADD COLUMN IF NOT EXISTS brand TEXT NOT NULL DEFAULT '';
"""


async def connect() -> None:
    global _pool
    if not config.DB_PASSWORD:
        log.warning("DB_PASSWORD yok: veritabanı kapalı (profil uçları çalışmaz)")
        return
    try:
        import asyncpg
        _pool = await asyncpg.create_pool(host=config.DB_HOST, port=config.DB_PORT, user=config.DB_USER,
                                          password=config.DB_PASSWORD, database=config.DB_NAME,
                                          min_size=1, max_size=5, command_timeout=10)
        async with _pool.acquire() as c:
            await c.execute(SCHEMA)
        log.info("PostgreSQL bağlı")
    except Exception as e:
        log.error("PostgreSQL bağlanamadı: %s", e)
        _pool = None


async def close() -> None:
    if _pool is not None:
        await _pool.close()


def ready() -> bool:
    return _pool is not None


_last_try = 0.0


async def ensure() -> bool:
    """Bağlantı yoksa (ör. API, Postgres'ten önce açıldıysa) en fazla 15 sn'de bir yeniden dener."""
    global _last_try
    if _pool is not None:
        return True
    import time
    if time.time() - _last_try < 15:
        return False
    _last_try = time.time()
    await connect()
    return _pool is not None


async def get_profile(device: str) -> Optional[dict]:
    async with _pool.acquire() as c:
        row = await c.fetchrow("SELECT data, updated_at FROM profiles WHERE device_id=$1", device)
    if not row:
        return None
    return {**json.loads(row["data"]), "updatedAt": int(row["updated_at"].timestamp() * 1000)}


async def put_profile(device: str, data: dict) -> None:
    async with _pool.acquire() as c:
        await c.execute("""INSERT INTO profiles (device_id, data, updated_at) VALUES ($1, $2::jsonb, now())
                           ON CONFLICT (device_id) DO UPDATE SET data=EXCLUDED.data, updated_at=now()""",
                        device, json.dumps(data, ensure_ascii=False))


async def replace_sessions(device: str, sessions: list) -> int:
    """Telefondaki listenin tamamıyla değiştirir (silinenler de silinir)."""
    async with _pool.acquire() as c:
        async with c.transaction():
            await c.execute("DELETE FROM charge_sessions WHERE device_id=$1", device)
            if sessions:
                await c.executemany(
                    "INSERT INTO charge_sessions (device_id, id, data, charged_at) VALUES ($1,$2,$3::jsonb, to_timestamp($4/1000.0))",
                    [(device, s["id"], json.dumps(s, ensure_ascii=False), s["chargedAt"]) for s in sessions])
    return len(sessions)


async def get_sessions(device: str, limit: int = 500) -> list:
    async with _pool.acquire() as c:
        rows = await c.fetch("SELECT data FROM charge_sessions WHERE device_id=$1 ORDER BY charged_at DESC LIMIT $2",
                             device, limit)
    return [json.loads(r["data"]) for r in rows]


# ── Kullanıcılar (Google girişi) ─────────────────────────────
import hashlib
import secrets
import uuid as _uuid


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def upsert_user(g: dict) -> dict:
    async with _pool.acquire() as c:
        row = await c.fetchrow("""INSERT INTO users (id, google_sub, email, name, picture) VALUES ($1,$2,$3,$4,$5)
            ON CONFLICT (google_sub) DO UPDATE SET email=EXCLUDED.email, name=EXCLUDED.name,
                picture=EXCLUDED.picture, last_login=now()
            RETURNING id, email, name, picture, created_at""",
            _uuid.uuid4().hex, g["sub"], g["email"], g["name"], g["picture"])
    return {"id": row["id"], "email": row["email"], "name": row["name"], "picture": row["picture"],
            "createdAt": int(row["created_at"].timestamp() * 1000)}


async def get_user(uid: str) -> Optional[dict]:
    async with _pool.acquire() as c:
        row = await c.fetchrow("SELECT id, email, name, picture, created_at FROM users WHERE id=$1", uid)
    if not row:
        return None
    return {"id": row["id"], "email": row["email"], "name": row["name"], "picture": row["picture"],
            "createdAt": int(row["created_at"].timestamp() * 1000)}


async def new_refresh(uid: str, device_id: str) -> str:
    token = secrets.token_urlsafe(32)
    async with _pool.acquire() as c:
        await c.execute("INSERT INTO refresh_tokens (hash, user_id, device_id) VALUES ($1,$2,$3)", _h(token), uid, device_id)
    return token


async def check_refresh(token: str, device_id: str) -> Optional[str]:
    """Yenileme anahtarı geçerli ve aynı cihaza aitse kullanıcı id'si."""
    async with _pool.acquire() as c:
        row = await c.fetchrow("""UPDATE refresh_tokens SET last_used=now() WHERE hash=$1 AND device_id=$2
                                  RETURNING user_id""", _h(token), device_id)
    return row["user_id"] if row else None


async def revoke_refresh(token: str) -> None:
    async with _pool.acquire() as c:
        await c.execute("DELETE FROM refresh_tokens WHERE hash=$1", _h(token))


async def migrate_device_to_user(device_id: str, uid: str) -> dict:
    """
    Girişte cihazdaki veriyi hesaba taşır.
    - Profil: hesapta yoksa cihazdakini taşır (varsa hesabınki kalır).
    - Şarj kayıtları: birleştirilir (aynı id tekrar eklenmez).
    - Favoriler vb.: hesapta yoksa taşınır.
    """
    owner = f"u:{uid}"
    moved = {"profile": False, "sessions": 0, "data": 0}
    async with _pool.acquire() as c:
        async with c.transaction():
            if not await c.fetchval("SELECT 1 FROM profiles WHERE device_id=$1", owner):
                r = await c.execute("UPDATE profiles SET device_id=$1 WHERE device_id=$2", owner, device_id)
                moved["profile"] = r.endswith("1")
            r = await c.execute("""INSERT INTO charge_sessions (device_id, id, data, charged_at)
                                   SELECT $1, id, data, charged_at FROM charge_sessions WHERE device_id=$2
                                   ON CONFLICT DO NOTHING""", owner, device_id)
            moved["sessions"] = int(r.split()[-1])
            await c.execute("DELETE FROM charge_sessions WHERE device_id=$1", device_id)
            r = await c.execute("""INSERT INTO user_data (owner, k, data, updated_at)
                                   SELECT $1, k, data, updated_at FROM user_data WHERE owner=$2
                                   ON CONFLICT DO NOTHING""", owner, device_id)
            moved["data"] = int(r.split()[-1])
            await c.execute("DELETE FROM user_data WHERE owner=$1", device_id)
            await c.execute("DELETE FROM profiles WHERE device_id=$1", device_id)
            await c.execute("UPDATE premium_subs SET owner=$1 WHERE owner=$2", owner, device_id)
    return moved


async def delete_user(uid: str) -> None:
    """Hesap ve tüm verisi kalıcı olarak silinir (Play hesap silme şartı)."""
    owner = f"u:{uid}"
    async with _pool.acquire() as c:
        async with c.transaction():
            await c.execute("DELETE FROM profiles WHERE device_id=$1", owner)
            await c.execute("DELETE FROM charge_sessions WHERE device_id=$1", owner)
            await c.execute("DELETE FROM user_data WHERE owner=$1", owner)
            await c.execute("DELETE FROM push_tokens WHERE owner=$1", owner)
            await c.execute("DELETE FROM premium_subs WHERE owner=$1", owner)
            await c.execute("DELETE FROM station_ratings WHERE owner=$1", owner)
            await c.execute("DELETE FROM rating_reports WHERE author=$1 OR reporter=$1", owner)
            await c.execute("DELETE FROM support_tickets WHERE owner=$1", owner)
            await c.execute("DELETE FROM users WHERE id=$1", uid)   # refresh_tokens CASCADE


async def get_guide(name: str, season: str, max_days: int) -> Optional[dict]:
    async with _pool.acquire() as c:
        row = await c.fetchrow("SELECT data FROM city_guides WHERE name=$1 AND season=$2 AND created_at > now() - make_interval(days => $3)",
                               name, season, max_days)
        return json.loads(row["data"]) if row else None


async def put_guide(name: str, season: str, data: dict) -> None:
    async with _pool.acquire() as c:
        await c.execute("INSERT INTO city_guides (name, season, data) VALUES ($1, $2, $3::jsonb) "
                        "ON CONFLICT (name, season) DO UPDATE SET data=EXCLUDED.data, created_at=now()", name, season,
                        json.dumps(data, ensure_ascii=False))


async def get_data(owner: str, k: str) -> Optional[Any]:
    async with _pool.acquire() as c:
        row = await c.fetchrow("SELECT data FROM user_data WHERE owner=$1 AND k=$2", owner, k)
    return json.loads(row["data"]) if row else None


async def put_data(owner: str, k: str, data: Any) -> None:
    async with _pool.acquire() as c:
        await c.execute("""INSERT INTO user_data (owner, k, data, updated_at) VALUES ($1,$2,$3::jsonb, now())
                           ON CONFLICT (owner, k) DO UPDATE SET data=EXCLUDED.data, updated_at=now()""",
                        owner, k, json.dumps(data, ensure_ascii=False))


# ── İstasyon puanları ─────────────────────────────────────────
async def put_rating(station_id: str, owner: str, stars: int, tags: list, comment: Optional[str]) -> None:
    async with _pool.acquire() as c:
        await c.execute("""INSERT INTO station_ratings (station_id, owner, stars, tags, comment, created_at)
                           VALUES ($1,$2,$3,$4,$5, now())
                           ON CONFLICT (station_id, owner) DO UPDATE SET stars=EXCLUDED.stars, tags=EXCLUDED.tags,
                               comment=EXCLUDED.comment, created_at=now()""",
                        station_id, owner, stars, tags, comment)


async def rating_summary(station_id: str, owner: Optional[str] = None) -> dict:
    async with _pool.acquire() as c:
        agg = await c.fetchrow("SELECT count(*) AS n, avg(stars)::float AS avg FROM station_ratings WHERE station_id=$1", station_id)
        tags = await c.fetch("""SELECT t, count(*) AS n FROM station_ratings, unnest(tags) AS t
                                WHERE station_id=$1 GROUP BY t ORDER BY n DESC""", station_id)
        recent = await c.fetch("""SELECT r.stars, r.tags, r.comment, r.created_at FROM station_ratings r
                                  WHERE r.station_id=$1 AND r.comment IS NOT NULL AND r.comment <> ''
                                    AND (SELECT count(*) FROM rating_reports x
                                         WHERE x.station_id=r.station_id AND x.author=r.owner) < $2
                                  ORDER BY r.created_at DESC LIMIT 10""", station_id, config.COMMENT_HIDE_REPORTS)
        mine = await c.fetchrow("SELECT stars, tags, comment FROM station_ratings WHERE station_id=$1 AND owner=$2",
                                station_id, owner) if owner else None
    return {"count": agg["n"], "avg": round(agg["avg"], 1) if agg["avg"] else None,
            "tags": {r["t"]: r["n"] for r in tags},
            "comments": [{"stars": r["stars"], "tags": list(r["tags"]), "comment": r["comment"],
                          "at": int(r["created_at"].timestamp() * 1000)} for r in recent],
            "mine": None if not mine else {"stars": mine["stars"], "tags": list(mine["tags"]), "comment": mine["comment"]}}


async def rating_avgs(station_ids: list) -> dict:
    if not station_ids:
        return {}
    async with _pool.acquire() as c:
        rows = await c.fetch("""SELECT station_id, count(*) AS n, avg(stars)::float AS avg FROM station_ratings
                                WHERE station_id = ANY($1::text[]) GROUP BY station_id""", station_ids)
    return {r["station_id"]: {"avg": round(r["avg"], 1), "count": r["n"]} for r in rows}


# ── Bildirim anahtarları ──
async def put_push_token(owner: str, token: str, prefs: dict) -> None:
    async with _pool.acquire() as c:
        await c.execute("""INSERT INTO push_tokens (token, owner, prefs, updated_at) VALUES ($1, $2, $3::jsonb, now())
                           ON CONFLICT (token) DO UPDATE SET owner=EXCLUDED.owner, prefs=EXCLUDED.prefs, updated_at=now()""",
                        token, owner, json.dumps(prefs))


async def delete_push_tokens(tokens: list) -> None:
    async with _pool.acquire() as c:
        await c.execute("DELETE FROM push_tokens WHERE token = ANY($1::text[])", tokens)


async def has_push_token(owner: str) -> bool:
    async with _pool.acquire() as c:
        return bool(await c.fetchval("SELECT 1 FROM push_tokens WHERE owner=$1 LIMIT 1", owner))


async def push_tokens_for(owners: list, pref: str) -> list:
    """Sahiplerin, ilgili bildirimi kapatmamış telefonlarının anahtarları."""
    async with _pool.acquire() as c:
        rows = await c.fetch("""SELECT token FROM push_tokens WHERE owner = ANY($1::text[])
                                AND COALESCE((prefs->>$2)::boolean, true)""", owners, pref)
    return [r["token"] for r in rows]


# ── Premium ──
async def put_premium(owner: str, token: str, product: str, state: str, expires_ts: int, test: bool) -> None:
    async with _pool.acquire() as c:
        await c.execute("""INSERT INTO premium_subs (purchase_token, owner, product, state, expires_at, test, checked_at)
                           VALUES ($1, $2, $3, $4, to_timestamp($5), $6, now())
                           ON CONFLICT (purchase_token) DO UPDATE SET owner=EXCLUDED.owner, state=EXCLUDED.state,
                           expires_at=EXCLUDED.expires_at, test=EXCLUDED.test, checked_at=now()""",
                        token, owner, product, state, expires_ts, test)


async def latest_premium(owner: str) -> Optional[dict]:
    async with _pool.acquire() as c:
        row = await c.fetchrow("""SELECT purchase_token, product, state, extract(epoch FROM expires_at)::bigint AS exp,
                                  test, extract(epoch FROM checked_at)::bigint AS checked
                                  FROM premium_subs WHERE owner=$1 ORDER BY expires_at DESC LIMIT 1""", owner)
    return dict(row) if row else None


async def report_comment(station_id: str, at_ms: int, comment: str, reporter: str, reason: str) -> Optional[dict]:
    """Yorumu bildir. Yorum, istasyon + yazılma zamanı (ms) + metinle bulunur. Dönüş: {author, reports} ya da None."""
    async with _pool.acquire() as c:
        row = await c.fetchrow("""SELECT owner, comment FROM station_ratings
                                  WHERE station_id=$1 AND comment=$2
                                  ORDER BY abs(extract(epoch FROM created_at) * 1000 - $3) LIMIT 1""",
                               station_id, comment, float(at_ms))
        if not row:
            return None
        if row["owner"] == reporter:
            return {"author": row["owner"], "reports": 0, "self": True}
        await c.execute("""INSERT INTO rating_reports (station_id, author, reporter, reason, comment)
                           VALUES ($1,$2,$3,$4,$5) ON CONFLICT (station_id, author, reporter)
                           DO UPDATE SET reason=EXCLUDED.reason, created_at=now()""",
                        station_id, row["owner"], reporter, reason, row["comment"])
        n = await c.fetchval("SELECT count(*) FROM rating_reports WHERE station_id=$1 AND author=$2",
                             station_id, row["owner"])
    return {"author": row["owner"], "reports": int(n)}


# ── Destek kayıtları ──────────────────────────────────────────
async def add_ticket(owner: str, category: str, message: str, contact: Optional[str], station: Optional[str],
                     lat: Optional[float], lng: Optional[float], app_version: Optional[str], device: Optional[str]) -> int:
    async with _pool.acquire() as c:
        return int(await c.fetchval("""INSERT INTO support_tickets
                (owner, category, message, contact, station, lat, lng, app_version, device)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id""",
                owner, category, message, contact, station, lat, lng, app_version, device))


async def set_ticket_slack(tid: int, ts: str) -> None:
    async with _pool.acquire() as c:
        await c.execute("UPDATE support_tickets SET slack_ts=$2 WHERE id=$1", tid, ts)


async def ticket_by_slack_ts(ts: str) -> Optional[dict]:
    async with _pool.acquire() as c:
        r = await c.fetchrow("SELECT id, owner, category FROM support_tickets WHERE slack_ts=$1", ts)
    return dict(r) if r else None


async def answer_ticket(tid: int, reply: str) -> None:
    async with _pool.acquire() as c:
        await c.execute("""UPDATE support_tickets SET reply=$2, status='answered', updated_at=now() WHERE id=$1""",
                        tid, reply)


async def my_tickets(owner: str, limit: int = 20) -> list:
    async with _pool.acquire() as c:
        rows = await c.fetch("""SELECT id, category, message, status, reply,
                                       extract(epoch FROM created_at)::bigint * 1000 AS at
                                FROM support_tickets WHERE owner=$1 ORDER BY created_at DESC LIMIT $2""", owner, limit)
    return [dict(r) for r in rows]


# ── İstasyon kataloğu ─────────────────────────────────────────
async def upsert_stations(items: list) -> None:
    """Google sonuçlarını kataloğa yazar (aynı istasyon gelirse günceller)."""
    if not items or _pool is None:
        return
    uniq = {x["id"]: x for x in items if x.get("id")}.values()
    live = [s for s in uniq if s.get("_live", True)]
    cat = [s for s in uniq if not s.get("_live", True)]
    rows = [(s["id"], s["name"][:200], s["operator"], (s.get("address") or "")[:300], s["lat"], s["lng"],
             json.dumps(s.get("connectors") or [], ensure_ascii=False), int(s.get("totalCount") or 0),
             s.get("availableCount"), int(s.get("maxKw") or 0), s.get("updated"), s.get("rating"),
             int(s.get("ratingCount") or 0), s.get("mapsUri")) for s in live]
    rows.sort(key=lambda r: r[0])        # aynı sırada kilit: eşzamanlı taramalarda kilitlenme olmasın
    crow = sorted([(s["id"], s["name"][:200], s["operator"], (s.get("address") or "")[:300], s["lat"], s["lng"],
                    s.get("mapsUri")) for s in cat], key=lambda r: r[0])
    for attempt in range(3):
        try:
            if rows:
                await _upsert_rows(rows)
            if crow:
                await _upsert_catalog_rows(crow)
            return
        except Exception as e:
            if attempt == 2:
                log.warning("Katalog yazılamadı: %s", e)


async def _upsert_rows(rows: list) -> None:
    async with _pool.acquire() as c:
        await c.executemany("""INSERT INTO stations (id, name, operator, address, lat, lng, connectors, total, available,
                                   max_kw, updated, rating, rating_n, maps_uri)
                               VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10,$11,$12,$13,$14)
                               ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, operator=EXCLUDED.operator,
                                   address=EXCLUDED.address, lat=EXCLUDED.lat, lng=EXCLUDED.lng,
                                   connectors=EXCLUDED.connectors, total=EXCLUDED.total, available=EXCLUDED.available,
                                   max_kw=EXCLUDED.max_kw, updated=EXCLUDED.updated, rating=EXCLUDED.rating,
                                   rating_n=EXCLUDED.rating_n, maps_uri=EXCLUDED.maps_uri, last_seen=now()""", rows)


async def _upsert_catalog_rows(rows: list) -> None:
    """Ucuz katalog sonucu: sadece ad, adres, konum güncellenir; daha önce alınmış soket ve doluluk korunur."""
    async with _pool.acquire() as c:
        await c.executemany("""INSERT INTO stations (id, name, operator, address, lat, lng, connectors, total, available,
                                   max_kw, updated, rating, rating_n, maps_uri)
                               VALUES ($1,$2,$3,$4,$5,$6,'[]'::jsonb,0,NULL,0,NULL,NULL,0,$7)
                               ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, operator=EXCLUDED.operator,
                                   address=EXCLUDED.address, lat=EXCLUDED.lat, lng=EXCLUDED.lng,
                                   maps_uri=COALESCE(EXCLUDED.maps_uri, stations.maps_uri), last_seen=now()""", rows)


async def station_point(station_id: str) -> Optional[tuple]:
    """İstasyonun konumu (katalog ya da EPDK); bilinmiyorsa None."""
    if _pool is None:
        return None
    table = "epdk_sites" if station_id.startswith("epdk-") else "stations"
    try:
        async with _pool.acquire() as c:
            r = await c.fetchrow(f"SELECT lat, lng FROM {table} WHERE id = $1", station_id)
    except Exception:
        return None
    return (r["lat"], r["lng"]) if r else None


async def stations_in_box(lat1: float, lat2: float, lng1: float, lng2: float) -> list:
    """Dikdörtgen içindeki katalog istasyonları (uygulamanın beklediği biçimde, mesafesiz)."""
    if _pool is None:
        return []
    async with _pool.acquire() as c:
        rows = await c.fetch("""SELECT * FROM stations WHERE lat BETWEEN $1 AND $2 AND lng BETWEEN $3 AND $4
                                  AND last_seen > now() - interval '60 days'""", lat1, lat2, lng1, lng2)
    return [{"id": r["id"], "name": r["name"], "operator": r["operator"], "address": r["address"],
             "lat": r["lat"], "lng": r["lng"], "connectors": json.loads(r["connectors"]) if isinstance(r["connectors"], str) else r["connectors"],
             "totalCount": r["total"], "availableCount": r["available"], "maxKw": r["max_kw"], "updated": r["updated"],
             "rating": r["rating"], "ratingCount": r["rating_n"], "mapsUri": r["maps_uri"]} for r in rows]
