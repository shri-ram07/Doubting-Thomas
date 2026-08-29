"""W1: derive the incident effectiveness plan."""

from __future__ import annotations

import json
import logging

from agents.run import AgentFailure, run_structured
from agents.schemas import IncidentPlan
from app.config import get_settings
from domain.models import EventType, Incident, PlanStatus
from store import get_store
from workflows.common import emit_event

log = logging.getLogger(__name__)


def _planner_input(incident: Incident) -> str:
    settings = get_settings()
    return (
        "Incident:\n"
        f"  id: {incident.incident_id}\n"
        f"  title: {incident.title}\n"
        f"  description: {incident.description}\n"
        f"  product_id: {incident.product_id}\n"
        f"  line_id: {incident.line_id}\n"
        f"  sop_ids: {incident.sop_ids}\n"
        "Org effectiveness policy:\n"
        f"  baseline_days: {settings.baseline_days}\n"
        "  windows: [30, 60, 90]\n"
    )


async def derive_incident_plan(incident_id: str) -> str:
    store = get_store()
    incident = store.get("incidents", incident_id)
    if incident is None:
        raise ValueError(f"unknown incident {incident_id}")
    if incident.plan_status is PlanStatus.READY:
        return "noop-ready"

    try:
        plan, _, usage = await run_structured(
            "planner_incident", _planner_input(incident), IncidentPlan
        )
        problems = []
        if plan.effectiveness.scope.product_id != incident.product_id:
            problems.append(
                f"plan scoped to {plan.effectiveness.scope.product_id!r}, "
                f"incident product is {incident.product_id!r}"
            )
        if problems:
            raise AgentFailure("; ".join(problems), [], usage)
    except AgentFailure as failure:
        log.error("plan derivation failed for %s: %s", incident_id, failure)

        def fail(txn):
            current = txn.get("incidents", incident_id)
            current.plan_status = PlanStatus.FAILED
            txn.put("incidents", current)

        store.transaction(fail)
        emit_event(
            store,
            incident_id=incident_id,
            type=EventType.PLAN_FAILED,
            summary=f"Effectiveness plan derivation failed: {failure}",
            actor="agent:planner_incident",
            detail={"error": str(failure), "usage": failure.usage},
            event_id=f"EV-plan-failed-{incident_id}-{incident.version}",
        )
        return "failed"

    def apply(txn):
        current = txn.get("incidents", incident_id)
        current.plan = plan
        current.plan_status = PlanStatus.READY
        txn.put("incidents", current)

    store.transaction(apply)
    emit_event(
        store,
        incident_id=incident_id,
        type=EventType.PLAN_DERIVED,
        summary=(
            f"Effectiveness plan: watch {plan.effectiveness.metric} for "
            f"{plan.effectiveness.scope.product_id} over windows {plan.effectiveness.windows}"
        ),
        actor="agent:planner_incident",
        detail={"plan": plan.model_dump(mode="json"), "usage": usage},
        event_id=f"EV-plan-{incident_id}-{incident.version}",
    )
    return "ready"
