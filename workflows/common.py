"""Shared workflow helpers: events, notifications, job enqueueing. Nothing else."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from domain.models import Event, EventType
from infra import tasks
from infra.clock import now
from infra.notify import slack_post
from store import Store

log = logging.getLogger(__name__)


def emit_event(
    store: Store,
    *,
    incident_id: str,
    type: EventType,
    summary: str,
    actor: str = "system",
    action_id: str | None = None,
    run_id: str | None = None,
    detail: dict[str, Any] | None = None,
    event_id: str | None = None,
) -> Event:
    """Append one timeline event. Pass a deterministic event_id from retried
    jobs so duplicate deliveries overwrite instead of duplicating."""
    event = Event(
        event_id=event_id or f"EV-{uuid.uuid4().hex[:12]}",
        incident_id=incident_id,
        action_id=action_id,
        run_id=run_id,
        type=type,
        at=now(),
        actor=actor,
        summary=summary,
        detail=detail or {},
    )
    return store.append_event(event)


async def notify_event(store: Store, event: Event) -> None:
    """Slack-post an event once (keyed by event id via notified_at)."""
    if event.notified_at is not None:
        return
    current = store.get("events", event.event_id) or event
    if current.notified_at is not None:
        return
    if await slack_post(f"[{event.type}] {event.summary}"):
        current.notified_at = now()
        store.put("events", current)
    else:
        log.warning("notification skipped or failed for event %s", event.event_id)


async def enqueue_job(
    path: str, body: dict, *, task_name: str, schedule_time: datetime | None = None
) -> None:
    await tasks.enqueue(path, body, task_name=task_name, schedule_time=schedule_time)
