"""
Slack'ten destek cevabı (Socket Mode).

Destek kaydı Slack kanalına bot olarak yazılır (chat.postMessage) ve mesajın kimliği (ts) kayda eklenir.
Serkan o mesaja konu içinden (thread) cevap yazınca:
  1. cevap support_tickets.reply alanına yazılır, durum "answered" olur,
  2. kullanıcının telefonuna bildirim gider ("Destek kaydına cevap var"),
  3. Slack'te konunun altına "Kullanıcıya iletildi" onayı düşer.

Socket Mode: sunucu Slack'e kendisi bağlanır (dışarıya yeni adres açmak gerekmez).
Gerekenler (secret): SLACK_BOT_TOKEN (xoxb-...), SLACK_APP_TOKEN (xapp-..., connections:write), SLACK_SUPPORT_CHANNEL (kanal kimliği C...).
Biri eksikse bu modül hiç çalışmaz; kayıtlar eskisi gibi webhook ile tek yönlü gider.
"""
import asyncio
import json
import logging
from typing import Optional

import httpx

from . import cache, config, db, push

log = logging.getLogger("evrota.slackbot")

API = "https://slack.com/api/"


def enabled() -> bool:
    return bool(config.SLACK_BOT_TOKEN and config.SLACK_APP_TOKEN and config.SLACK_SUPPORT_CHANNEL)


async def _api(client: httpx.AsyncClient, method: str, payload: dict, token: Optional[str] = None) -> dict:
    r = await client.post(API + method, json=payload,
                          headers={"Authorization": f"Bearer {token or config.SLACK_BOT_TOKEN}",
                                   "Content-Type": "application/json; charset=utf-8"})
    try:
        data = r.json()
    except Exception:
        data = {"ok": False, "error": f"HTTP {r.status_code}"}
    if not data.get("ok"):
        log.warning("Slack %s: %s", method, data.get("error"))
    return data


async def post_ticket(text: str) -> Optional[str]:
    """Kaydı kanala bot olarak yazar; mesaj kimliğini (ts) döner. Bot ayarlı değilse None."""
    if not (config.SLACK_BOT_TOKEN and config.SLACK_SUPPORT_CHANNEL):
        return None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0)) as client:
            d = await _api(client, "chat.postMessage", {"channel": config.SLACK_SUPPORT_CHANNEL, "text": text[:3500],
                                                         "unfurl_links": False})
            return d.get("ts") if d.get("ok") else None
    except Exception as e:
        log.warning("Slack kaydı yazılamadı: %s", e)
        return None


async def _handle_message(client: httpx.AsyncClient, ev: dict) -> None:
    """Kanaldaki bir kayıt mesajına konu içinden yazılan insan cevabı."""
    if ev.get("type") != "message" or ev.get("subtype") or ev.get("bot_id"):
        return
    if ev.get("channel") != config.SLACK_SUPPORT_CHANNEL:
        return
    thread, ts, text = ev.get("thread_ts"), ev.get("ts"), (ev.get("text") or "").strip()
    if not thread or thread == ts or not text:
        return
    # Aynı olay iki kez gelirse (yeniden bağlanma) bir kez işle
    if await cache.incr(f"slk:ev:{ts}", 86400) > 1:
        return
    t = await db.ticket_by_slack_ts(thread)
    if not t:
        return
    await db.answer_ticket(t["id"], text[:2000])
    tokens = await db.push_tokens_for([t["owner"]], "support")
    sent = 0
    if tokens:
        invalid = await push.send(tokens, "Destek kaydına cevap var", text[:120],
                                  {"type": "support", "ticket": str(t["id"])})
        if invalid:
            await db.delete_push_tokens(invalid)
        sent = len(tokens) - len(invalid or [])
    note = ("Kullanıcıya iletildi (bildirim gönderildi)." if sent else
            "Cevap kaydedildi; kullanıcı destek ekranını açınca görecek (telefonunda bildirim izni yok).")
    await _api(client, "chat.postMessage", {"channel": config.SLACK_SUPPORT_CHANNEL, "thread_ts": thread, "text": note})


async def loop() -> None:
    """Socket Mode bağlantısı; koparsa yeniden bağlanır."""
    if not enabled():
        log.info("Slack Socket Mode kapalı (SLACK_BOT_TOKEN / SLACK_APP_TOKEN / SLACK_SUPPORT_CHANNEL eksik)")
        return
    import websockets   # uvicorn[standard] ile gelir
    delay = 5
    while True:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
                d = await _api(client, "apps.connections.open", {}, token=config.SLACK_APP_TOKEN)
                url = d.get("url")
                if not url:
                    raise RuntimeError(d.get("error") or "bağlantı adresi alınamadı")
                async with websockets.connect(url, ping_interval=30, max_size=2 ** 20) as ws:
                    log.info("Slack Socket Mode bağlandı")
                    delay = 5
                    async for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("envelope_id"):
                            await ws.send(json.dumps({"envelope_id": msg["envelope_id"]}))   # hemen onayla
                        if msg.get("type") == "disconnect":
                            break
                        if msg.get("type") == "events_api":
                            ev = (msg.get("payload") or {}).get("event") or {}
                            try:
                                await _handle_message(client, ev)
                            except Exception as e:
                                log.warning("Slack olayı işlenemedi: %s", e)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("Slack Socket Mode koptu: %s; %d sn sonra tekrar", e, delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 300)
