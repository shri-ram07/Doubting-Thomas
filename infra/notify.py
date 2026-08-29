"""Slack incoming-webhook adapter. No-op when unset; failure never blocks."""

from __future__ import annotations

import logging

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)


async def slack_post(text: str) -> bool:
    """Post one message. Returns True on success; logs and returns False otherwise."""
    url = get_settings().slack_webhook_url
    if not url:
        return False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(url, json={"text": text})
        if response.status_code == 200:
            return True
        log.warning("slack webhook returned %s: %s", response.status_code, response.text[:200])
    except httpx.HTTPError as exc:
        log.warning("slack webhook failed: %s", exc)
    return False
