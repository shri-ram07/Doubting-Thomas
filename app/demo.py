"""Demo-only controls: reset the register, advance the evidence data.

Everything here is gated on DEMO_MODE and exists so the fixed demo scenario can be
driven from the browser instead of a terminal. No product logic lives here — the
reset writes through the same Store the workflows use, and the reseed reuses the
row builders in scripts/seed_bigquery.py so the demo data has one definition.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse

from app.config import get_settings
from domain.models import Incident, entity_id
from infra.clock import now
from store import Store, get_store
from workflows.common import enqueue_job

log = logging.getLogger(__name__)

router = APIRouter(prefix="/demo")

DEMO_INCIDENT_ID = "INC-0417"
RECURRENCE_INCIDENT_ID = "INC-0442"
DEMO_INCIDENT_IDS = (DEMO_INCIDENT_ID, RECURRENCE_INCIDENT_ID)

# Everything written against an incident, cleared before reseeding it.
OWNED_COLLECTIONS = ("verification_runs", "effectiveness_checks", "approvals", "events", "actions")

DEMO_INCIDENT_TITLE = "Luer connector disconnections on Cardio-Set 12"
DEMO_INCIDENT_DESCRIPTION = (
    "14 customer complaints: luer connectors disconnecting from Cardio-Set 12 "
    "(P-2201) tubing during use. Root cause: worn torque driver on line L3 and "
    "night-shift operators skipping the torque verification step."
)
# The complaint baseline looks back 90 days from the incident's opened date, so the
# demo incident has to have been opened long enough ago for that window to hold data.
DEMO_INCIDENT_AGE_DAYS = 100


def delete_incident(store: Store, incident_id: str) -> int:
    """Delete one incident and everything hanging off it. Returns the document count."""
    deleted = 0
    for collection in OWNED_COLLECTIONS:
        for entity in store.list(collection, incident_id=incident_id):
            if store.delete(collection, entity_id(collection, entity)):
                deleted += 1
    if store.delete("incidents", incident_id):
        deleted += 1
    return deleted


def delete_action(store: Store, action_id: str) -> int:
    """Delete one action with its verification runs and its own events. The incident
    and anything belonging to its sibling actions are left alone."""
    deleted = 0
    for collection in ("verification_runs", "events"):
        for entity in store.list(collection, action_id=action_id):
            if store.delete(collection, entity_id(collection, entity)):
                deleted += 1
    if store.delete("actions", action_id):
        deleted += 1
    return deleted


def clear_demo_documents(store: Store) -> int:
    """Delete the demo incidents and everything hanging off them. Returns the count."""
    return sum(delete_incident(store, iid) for iid in DEMO_INCIDENT_IDS)


def seed_demo_incident(store: Store) -> Incident:
    """Write INC-0417 with no actions on it — the blank canvas the demo starts from."""
    return store.put(
        "incidents",
        Incident(
            incident_id=DEMO_INCIDENT_ID,
            title=DEMO_INCIDENT_TITLE,
            description=DEMO_INCIDENT_DESCRIPTION,
            product_id="P-2201",
            line_id="L3",
            sop_ids=["SOP-117"],
            opened_at=now() - timedelta(days=DEMO_INCIDENT_AGE_DAYS),
        ),
    )


async def reset_demo(store: Store) -> int:
    """Clear the demo incidents, reseed INC-0417, and kick off the jobs its creation
    would normally trigger. The recurrence check is what stores the embedding, without
    which a later recurrence incident has nothing to match against."""
    deleted = clear_demo_documents(store)
    seed_demo_incident(store)
    await enqueue_job(
        "/jobs/derive-incident-plan", {"incident_id": DEMO_INCIDENT_ID},
        task_name=f"plan-{DEMO_INCIDENT_ID}-{now():%Y%m%d%H%M%S}",
    )
    await enqueue_job(
        "/jobs/recurrence-check", {"incident_id": DEMO_INCIDENT_ID},
        task_name=f"recur-{DEMO_INCIDENT_ID}-{now():%Y%m%d%H%M%S}",
    )
    return deleted


def complete_training() -> int:
    """Load the phase-2 training records: the 8 gap operators get their rev C sign-off."""
    from scripts import seed_bigquery

    rows = seed_bigquery.phase2_rows(now().date())
    seed_bigquery.load("training_records", rows, truncate=False)
    return len(rows)


def _require_demo_mode() -> None:
    if not get_settings().demo_mode:
        raise HTTPException(status_code=404, detail="demo controls are disabled")


@router.post("/reset")
async def demo_reset():
    _require_demo_mode()
    deleted = await reset_demo(get_store())
    log.info("demo reset: %d documents deleted", deleted)
    return RedirectResponse("/", status_code=303)


@router.post("/incidents/{incident_id}/delete")
async def demo_delete_incident(incident_id: str):
    _require_demo_mode()
    store = get_store()
    if store.get("incidents", incident_id) is None:
        raise HTTPException(status_code=404, detail="unknown incident")
    deleted = delete_incident(store, incident_id)
    log.info("demo delete: incident %s, %d documents", incident_id, deleted)
    return RedirectResponse("/", status_code=303)


@router.post("/actions/{action_id}/delete")
async def demo_delete_action(action_id: str):
    _require_demo_mode()
    store = get_store()
    action = store.get("actions", action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="unknown action")
    incident_id = action.incident_id
    deleted = delete_action(store, action_id)
    log.info("demo delete: action %s, %d documents", action_id, deleted)
    return RedirectResponse(f"/incidents/{incident_id}", status_code=303)


@router.post("/complete-training")
async def demo_complete_training():
    _require_demo_mode()
    count = complete_training()
    log.info("demo: loaded %d phase-2 training records", count)
    return RedirectResponse(f"/incidents/{DEMO_INCIDENT_ID}", status_code=303)
