"""W4: scheduled effectiveness check over outcome data; reopen on failure."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from agents.run import AgentFailure, run_structured
from agents.schemas import ContainmentProposal
from app.config import get_settings
from domain.effectiveness import describe, evaluate
from domain.models import (
    Approval,
    CheckState,
    EffectivenessCheck,
    EffectivenessRule,
    EventType,
    Incident,
    IncidentState,
    RateWindow,
    Reopen,
    ReopenReason,
)
from domain.transitions import transition
from evidence.ops_tools import complaint_rate
from infra.clock import now
from store import Store, get_store
from workflows.common import emit_event, notify_event

log = logging.getLogger(__name__)

TERMINAL_CHECK_STATES = {CheckState.PASS, CheckState.FAIL, CheckState.SKIPPED, CheckState.FAILED}


def _window(raw: dict) -> RateWindow:
    return RateWindow(
        complaints=raw["complaints"],
        units=raw["units"],
        rate_per_10k=raw["rate_per_10k"],
        start=datetime.fromisoformat(raw["start"]),
        end=datetime.fromisoformat(raw["end"]),
    )


def latest_verified_at(store: Store, incident_id: str) -> datetime | None:
    stamps = [
        a.verified_at
        for a in store.list("actions", incident_id=incident_id)
        if a.verified_at is not None
    ]
    return max(stamps) if stamps else None


def containment_input(incident: Incident, trend_detail: str, reason: str) -> str:
    actions = get_store().list("actions", incident_id=incident.incident_id)
    action_lines = "\n".join(
        f"  {a.action_id} [{a.state}]: {a.text}" for a in actions
    )
    return (
        f"Reopen reason: {reason}\n"
        "Incident:\n"
        f"  id: {incident.incident_id}\n  title: {incident.title}\n"
        f"  description: {incident.description}\n"
        f"  product_id: {incident.product_id}\n  line_id: {incident.line_id}\n"
        f"Actions:\n{action_lines}\n"
        "Trend numbers:\n"
        f"  {trend_detail}\n"
    )


async def reopen_with_containment(
    store: Store,
    incident_id: str,
    reason: ReopenReason,
    detail: dict,
    containment_input_builder,
    *,
    key: str,
) -> None:
    """Shared FAIL/recurrence path: reopen, draft containment, request approval."""

    def reopen(txn) -> bool:
        current = txn.get("incidents", incident_id)
        if current.state not in (IncidentState.WATCHING, IncidentState.EFFECTIVE):
            return False
        transition(current, IncidentState.REOPENED, str(reason))
        current.reopen = Reopen(reason=reason, at=now(), detail=detail)
        txn.put("incidents", current)
        return True

    if not store.transaction(reopen):
        return
    reopen_event = emit_event(
        store,
        incident_id=incident_id,
        type=EventType.INCIDENT_REOPENED,
        summary=f"Incident {incident_id} REOPENED ({reason})",
        detail=detail,
        event_id=f"EV-reopen-{key}",
    )
    await notify_event(store, reopen_event)

    incident = store.get("incidents", incident_id)
    try:
        proposal, _, usage = await run_structured(
            "containment", containment_input_builder(incident), ContainmentProposal
        )
    except AgentFailure as failure:
        log.error("containment drafting failed for %s: %s", incident_id, failure)
        emit_event(
            store,
            incident_id=incident_id,
            type=EventType.PLAN_FAILED,
            summary=f"Containment drafting failed for {incident_id}; a human must propose containment",
            actor="agent:containment",
            detail={"error": str(failure), "usage": failure.usage},
            event_id=f"EV-containment-failed-{key}",
        )
        return

    approval_id = f"APR-{key}"
    existing = store.get("approvals", approval_id)
    if existing is None:
        store.put(
            "approvals",
            Approval(approval_id=approval_id, incident_id=incident_id, proposal=proposal),
        )
    approval_event = emit_event(
        store,
        incident_id=incident_id,
        type=EventType.APPROVAL_REQUESTED,
        summary=f"Containment proposed for {incident_id}: {proposal.summary[:200]} (approval {approval_id} PENDING)",
        actor="agent:containment",
        detail={"proposal": proposal.model_dump(mode="json"), "approval_id": approval_id, "usage": usage},
        event_id=f"EV-approval-req-{key}",
    )
    await notify_event(store, approval_event)


async def run_effectiveness_check(incident_id: str, window_days: int, as_of: datetime) -> str:
    store = get_store()
    settings = get_settings()
    check_id = f"{incident_id}-d{window_days}"
    check = store.get("effectiveness_checks", check_id)
    if check is not None and check.state in TERMINAL_CHECK_STATES:
        return f"noop-{check.state.lower()}"

    incident = store.get("incidents", incident_id)
    if incident is None:
        raise ValueError(f"unknown incident {incident_id}")
    rule = EffectivenessRule(
        min_improvement=settings.min_improvement, min_units=settings.min_units
    )
    if check is None:
        check = EffectivenessCheck(
            check_id=check_id, incident_id=incident_id, window_days=window_days,
            as_of=as_of, rule=rule,
        )

    if incident.state is not IncidentState.WATCHING:
        check.state = CheckState.SKIPPED
        check.result_detail = f"incident is {incident.state}, not WATCHING"
        store.put("effectiveness_checks", check)
        emit_event(
            store, incident_id=incident_id, type=EventType.CHECK_SKIPPED,
            summary=f"Day-{window_days} check skipped: incident is {incident.state}",
            event_id=f"EV-check-{check_id}",
        )
        return "skipped-not-watching"

    verified_at = latest_verified_at(store, incident_id)
    if verified_at is None:
        raise ValueError(f"incident {incident_id} is WATCHING but has no verified actions")

    baseline_days = settings.baseline_days
    if incident.plan is not None:
        baseline_days = incident.plan.effectiveness.baseline_days
    baseline_start = (incident.opened_at - timedelta(days=baseline_days)).date()
    baseline_end = incident.opened_at.date()
    observed_start = verified_at.date()
    observed_end = as_of.date()

    baseline_raw = await complaint_rate(incident.product_id, baseline_start, baseline_end)
    observed_raw = await complaint_rate(incident.product_id, observed_start, observed_end)
    baseline = _window(baseline_raw)
    observed = _window(observed_raw)

    state = evaluate(baseline, observed, rule)
    check.state = state
    check.baseline = baseline
    check.observed = observed
    check.result_detail = describe(baseline, observed, rule, state)
    store.put("effectiveness_checks", check)

    event_type = {
        CheckState.PASS: EventType.CHECK_PASSED,
        CheckState.FAIL: EventType.CHECK_FAILED,
        CheckState.SKIPPED: EventType.CHECK_SKIPPED,
    }[state]
    check_event = emit_event(
        store,
        incident_id=incident_id,
        type=event_type,
        summary=f"Day-{window_days} effectiveness check: {state} — {check.result_detail}",
        detail={
            "baseline": baseline.model_dump(mode="json"),
            "observed": observed.model_dump(mode="json"),
            "complaint_record_ids": observed_raw["complaint_record_ids"],
        },
        event_id=f"EV-check-{check_id}",
    )
    await notify_event(store, check_event)

    if state is CheckState.FAIL:
        await reopen_with_containment(
            store,
            incident_id,
            ReopenReason.EFFECTIVENESS_FAILED,
            {"window_days": window_days, "detail": check.result_detail},
            lambda inc: containment_input(
                inc, check.result_detail, f"day-{window_days} effectiveness check FAILED"
            ),
            key=check_id,
        )
        return "fail-reopened"

    if state is CheckState.PASS:
        windows = [30, 60, 90]
        if incident.plan is not None:
            windows = incident.plan.effectiveness.windows
        if window_days >= max(windows):
            def make_effective(txn):
                current = txn.get("incidents", incident_id)
                if current.state is IncidentState.WATCHING:
                    transition(current, IncidentState.EFFECTIVE, "all windows passed")
                    txn.put("incidents", current)

            store.transaction(make_effective)
            effective_event = emit_event(
                store, incident_id=incident_id, type=EventType.INCIDENT_EFFECTIVE,
                summary=f"All effectiveness windows passed; incident {incident_id} is EFFECTIVE",
                event_id=f"EV-effective-{incident_id}",
            )
            await notify_event(store, effective_event)
            return "pass-effective"
        return "pass"
    return "skipped-low-volume"
