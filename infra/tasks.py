"""Cloud Tasks adapter: named (idempotent) HTTP tasks, with a SYNC_JOBS switch
that runs the workflow inline for local dev, tests, and the demo script."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime

from app.config import get_settings

log = logging.getLogger(__name__)

_TASK_NAME_SAFE = re.compile(r"[^A-Za-z0-9_-]")


async def enqueue(path: str, body: dict, *, task_name: str, schedule_time: datetime | None = None) -> None:
    """Enqueue a job with a deterministic task name (duplicate names are no-ops)."""
    settings = get_settings()
    if settings.sync_jobs:
        await _run_inline(path, body)
        return
    await asyncio.to_thread(_enqueue_cloud_task, path, body, task_name, schedule_time)


def _enqueue_cloud_task(path: str, body: dict, task_name: str, schedule_time: datetime | None) -> None:
    from google.api_core.exceptions import AlreadyExists
    from google.cloud import tasks_v2

    settings = get_settings()
    client = tasks_v2.CloudTasksClient()
    queue_path = client.queue_path(
        settings.google_cloud_project, settings.google_cloud_location, settings.tasks_queue
    )
    safe_name = _TASK_NAME_SAFE.sub("-", task_name)
    task: dict = {
        "name": f"{queue_path}/tasks/{safe_name}",
        "http_request": {
            "http_method": tasks_v2.HttpMethod.POST,
            "url": f"{settings.service_url}{path}",
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body).encode(),
        },
    }
    if settings.tasks_service_account:
        task["http_request"]["oidc_token"] = {
            "service_account_email": settings.tasks_service_account,
            "audience": settings.service_url,
        }
    elif settings.job_secret:
        task["http_request"]["headers"]["X-Job-Secret"] = settings.job_secret
    if schedule_time is not None:
        task["schedule_time"] = schedule_time
    try:
        client.create_task(parent=queue_path, task=task)
    except AlreadyExists:
        log.info("task %s already enqueued; no-op", safe_name)


async def _run_inline(path: str, body: dict) -> None:
    """SYNC_JOBS mode: execute the workflow for a job path in-process."""
    import workflows.contract
    import workflows.effectiveness
    import workflows.plan
    import workflows.recurrence
    import workflows.verify

    if path == "/jobs/derive-incident-plan":
        await workflows.plan.derive_incident_plan(body["incident_id"])
    elif path == "/jobs/derive-action-contract":
        await workflows.contract.derive_action_contract(body["action_id"])
    elif path == "/jobs/verify-claim":
        await workflows.verify.verify_claim(body["action_id"], body["claim_id"])
    elif path == "/jobs/effectiveness-check":
        await workflows.effectiveness.run_effectiveness_check(
            body["incident_id"], body["window_days"], datetime.fromisoformat(body["as_of"])
        )
    elif path == "/jobs/recurrence-check":
        await workflows.recurrence.check_recurrence(body["incident_id"])
    else:
        raise ValueError(f"unknown job path {path!r}")
