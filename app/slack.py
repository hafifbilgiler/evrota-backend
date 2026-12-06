"""
Slack bildirimleri (Incoming Webhook). SLACK_SUPPORT_WEBHOOK boşsa hiçbir şey göndermez.
Yorum bildirimleri burada; sonraki sürümde canlı destekte AI'ın çözemediği konuşmalar da buradan gelir.
"""
import logging

import httpx

from . import config

log = logging.getLogger("evrota.slack")


async def send(text: str) -> bool:
    if not config.SLACK_SUPPORT_WEBHOOK:
        return False
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0)) as client:
            r = await client.post(config.SLACK_SUPPORT_WEBHOOK, json={"text": text[:3500]})
            if r.status_code != 200:
                log.warning("Slack HTTP %s: %s", r.status_code, r.text[:200])
                return False
            return True
    except Exception as e:
        log.warning("Slack gönderilemedi: %s", e)
        return False
