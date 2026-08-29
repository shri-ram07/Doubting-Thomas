"""now() with a demo override so effectiveness windows can be simulated."""

from __future__ import annotations

from datetime import UTC, datetime

from app.config import get_settings


def now() -> datetime:
    demo_now = get_settings().demo_now
    if demo_now:
        parsed = datetime.fromisoformat(demo_now)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.now(UTC)
