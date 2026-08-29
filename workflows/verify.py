"""W3: verify a completion claim against its evidence contract (the core)."""

from __future__ import annotations

import json
import logging
from datetime import timedelta

from agents.run import AgentFailure, run_structured
from agents.schemas import (
    EvidenceRequirement,
    InvestigatorReport,
    ReportStatus,
    Verdict,
    VerdictDecision,
)
from app.config import get_settings
from domain.citations import verify_citations
from domain.models import ActionState, EventType, IncidentState, RunState, ToolCall
from domain.transitions import transition
from infra.clock import now
from store import Store, get_store
from workflows.common import emit_event, enqueue_job, notify_event

import asyncio

log = logging.getLogger(__name__)

DECISION_TO_STATE = {
    VerdictDecision.VERIFIED: ActionState.VERIFIED,
    VerdictDecision.REJECTED: ActionState.REJECTED,
    VerdictDecision.INCONCLUSIVE: ActionState.INCONCLUSIVE,
}

INCOMPLETE = {ReportStatus.FAILED, ReportStatus.TAINTED, ReportStatus.UNDETERMINED}


def _merge_usage(total: dict, part: dict) -> None:
    for model, numbers in part.items():
        entry = total.setdefault(model, {"input_tokens": 0, "output_tokens": 0, "calls": 0})
        for key in entry:
            entry[key] += numbers.get(key, 0)


def _investigator_input(requirement: EvidenceRequirement) -> str:
    return (
        f"Today (UTC): {now().date().isoformat()}\n"
        "Evidence requirement to investigate:\n"
        f"{requirement.model_dump_json(indent=2)}\n"
    )


async def _investigate(requirement: EvidenceRequirement) -> tuple[InvestigatorReport, list[ToolCall], dict]:
    agent = f"investigator_{requirement.investigator}"
    try:
        report, calls, usage = await run_structured(
            agent, _investigator_input(requirement), InvestigatorReport
        )
        if report.requirement_id != requirement.requirement_id or report.investigator != requirement.investigator:
            report = report.model_copy(
                update={
                    "requirement_id": requirement.requirement_id,
                    "investigator": requirement.investigator,
                }
            )
        return report, calls, usage
    except AgentFailure as failure:
        log.error("investigator %s failed on %s: %s", agent, requirement.requirement_id, failure)
        report = InvestigatorReport(
            requirement_id=requirement.requirement_id,
            investigator=requirement.investigator,
            status=ReportStatus.FAILED,
            findings=[],
            gaps=[],
            summary=f"Investigation failed: {failure}",
        )
        return report, failure.tool_calls, failure.usage


def _adjudicator_input(contract, reports: list[InvestigatorReport]) -> str:
    return (
        "Evidence contract:\n"
        f"{contract.model_dump_json(indent=2)}\n"
        "Investigator reports:\n"
        f"{json.dumps([r.model_dump(mode='json') for r in reports], indent=2)}\n"
    )


async def _adjudicate(
    contract, reports: list[InvestigatorReport], overrides: list[str], usage: dict, store: Store,
    *, incident_id: str, action_id: str, claim_id: str,
) -> Verdict:
    incomplete = [r for r in reports if r.status in INCOMPLETE]
    if incomplete:
        overrides.append("ADJUDICATOR_SKIPPED")
        statuses = ", ".join(f"{r.requirement_id}={r.status}" for r in incomplete)
        gaps = [g.description for r in reports for g in r.gaps]
        return Verdict(
            decision=VerdictDecision.INCONCLUSIVE,
            rationale=f"Deterministic: evidence could not be fully established ({statuses}); a human must decide.",
            cited_finding_ids=[],
            gaps_for_owner=gaps,
            confidence=1.0,
        )
    try:
        verdict, _, adjudicator_usage = await run_structured(
            "adjudicator", _adjudicator_input(contract, reports), Verdict
        )
        _merge_usage(usage, adjudicator_usage)
    except AgentFailure as failure:
        _merge_usage(usage, failure.usage)
        overrides.append("ADJUDICATOR_FAILED")
        return Verdict(
            decision=VerdictDecision.INCONCLUSIVE,
            rationale=f"Adjudicator failed ({failure}); a human must decide.",
            cited_finding_ids=[],
            gaps_for_owner=[g.description for r in reports for g in r.gaps],
            confidence=1.0,
        )

    known_finding_ids = {f.finding_id for r in reports for f in r.findings}
    cited = [fid for fid in verdict.cited_finding_ids if fid in known_finding_ids]
    if cited != verdict.cited_finding_ids:
        verdict = verdict.model_copy(update={"cited_finding_ids": cited})

    if verdict.decision is VerdictDecision.VERIFIED and any(
        r.status is not ReportStatus.SATISFIED for r in reports
    ):
        overrides.append("ADJUDICATOR_DISAGREEMENT")
        emit_event(
            store,
            incident_id=incident_id,
            action_id=action_id,
            run_id=claim_id,
            type=EventType.VERDICT_OVERRIDDEN,
            summary="Policy guard: adjudicator said VERIFIED despite unsatisfied requirements; downgraded to INCONCLUSIVE",
            detail={"adjudicator_rationale": verdict.rationale},
            event_id=f"EV-guard-{claim_id}",
        )
        verdict = verdict.model_copy(
            update={
                "decision": VerdictDecision.INCONCLUSIVE,
                "rationale": "Policy guard override (ADJUDICATOR_DISAGREEMENT): "
                + verdict.rationale,
            }
        )
    return verdict


async def _maybe_start_watching(store: Store, incident_id: str) -> None:
    actions = store.list("actions", incident_id=incident_id)
    relevant = [a for a in actions if a.state is not ActionState.CANCELLED]
    if not relevant or any(a.state is not ActionState.VERIFIED for a in relevant):
        return
    incident = store.get("incidents", incident_id)
    if incident is None or incident.state is not IncidentState.OPEN:
        return

    def watch(txn):
        current = txn.get("incidents", incident_id)
        if current.state is IncidentState.OPEN:
            transition(current, IncidentState.WATCHING, "all actions verified")
            txn.put("incidents", current)
            return True
        return False

    if not store.transaction(watch):
        return
    verified_at = max(a.verified_at for a in relevant if a.verified_at is not None)
    event = emit_event(
        store,
        incident_id=incident_id,
        type=EventType.WATCH_STARTED,
        summary=f"All actions verified; watching outcome data for {incident_id} (30/60/90 days)",
        event_id=f"EV-watch-{incident_id}",
    )
    settings = get_settings()
    if not settings.demo_mode:
        windows = [30, 60, 90]
        if incident.plan is not None:
            windows = incident.plan.effectiveness.windows
        for days in windows:
            as_of = verified_at + timedelta(days=days)
            await enqueue_job(
                "/jobs/effectiveness-check",
                {"incident_id": incident_id, "window_days": days, "as_of": as_of.isoformat()},
                task_name=f"check-{incident_id}-d{days}",
                schedule_time=as_of,
            )
    await notify_event(store, event)


async def verify_claim(action_id: str, claim_id: str) -> str:
    store = get_store()
    settings = get_settings()
    run = store.get("verification_runs", claim_id)
    if run is None:
        raise ValueError(f"unknown claim {claim_id}")
    if run.action_id != action_id:
        raise ValueError(f"claim {claim_id} belongs to {run.action_id}, not {action_id}")

    def fresh(started_at) -> bool:
        return (
            started_at is not None
            and (now() - started_at).total_seconds() <= settings.run_stale_after_s
        )

    if run.state is RunState.COMPLETED:
        return "noop-completed"
    if run.state is RunState.RUNNING and fresh(run.started_at):
        return "noop-running"

    def claim(txn) -> str:
        current_run = txn.get("verification_runs", claim_id)
        if current_run.state is RunState.COMPLETED:
            return "noop-completed"
        if current_run.state is RunState.RUNNING and fresh(current_run.started_at):
            return "noop-running"
        restarted = current_run.state is RunState.RUNNING
        action = txn.get("actions", action_id)
        if action.state is ActionState.CLAIMED:
            transition(action, ActionState.VERIFYING, "verification started")
            txn.put("actions", action)
        elif action.state is not ActionState.VERIFYING:
            current_run.state = RunState.COMPLETED
            current_run.finished_at = now()
            current_run.error = f"action is {action.state}; not verifiable"
            txn.put("verification_runs", current_run)
            return "noop-action-not-verifiable"
        current_run.state = RunState.RUNNING
        current_run.started_at = now()
        current_run.finished_at = None
        current_run.reports = []
        current_run.tool_calls = []
        current_run.verdict = None
        current_run.overrides = []
        current_run.usage = {}
        current_run.error = None
        txn.put("verification_runs", current_run)
        return "restarted" if restarted else "claimed"

    claimed = store.transaction(claim)
    if claimed.startswith("noop"):
        return claimed

    emit_event(
        store,
        incident_id=run.incident_id,
        action_id=action_id,
        run_id=claim_id,
        type=EventType.RUN_STARTED,
        summary=f"Verification run started for {action_id}"
        + (" (stale run restarted)" if claimed == "restarted" else ""),
        event_id=f"EV-run-started-{claim_id}",
    )

    contract = run.contract_snapshot
    results = await asyncio.gather(*(_investigate(r) for r in contract.requirements))
    reports = [r for r, _, _ in results]
    tool_calls = [call for _, calls, _ in results for call in calls]
    usage: dict = {}
    for _, _, part in results:
        _merge_usage(usage, part)

    overrides: list[str] = []
    checked_reports, violations = verify_citations(reports, tool_calls)
    if violations:
        overrides.append("CITATION_INTEGRITY")
        emit_event(
            store,
            incident_id=run.incident_id,
            action_id=action_id,
            run_id=claim_id,
            type=EventType.VERDICT_OVERRIDDEN,
            summary="Citation integrity: findings cited records never fetched; reports tainted",
            detail={"violations": violations},
            event_id=f"EV-citation-{claim_id}",
        )

    for report in checked_reports:
        emit_event(
            store,
            incident_id=run.incident_id,
            action_id=action_id,
            run_id=claim_id,
            type=EventType.INVESTIGATION_REPORTED,
            summary=f"{report.investigator} investigator: {report.requirement_id} {report.status} — {report.summary[:200]}",
            actor=f"agent:investigator_{report.investigator}",
            detail={"report": report.model_dump(mode="json")},
            event_id=f"EV-report-{claim_id}-{report.requirement_id}",
        )

    verdict = await _adjudicate(
        contract, checked_reports, overrides, usage, store,
        incident_id=run.incident_id, action_id=action_id, claim_id=claim_id,
    )

    def finalize(txn) -> str:
        current_run = txn.get("verification_runs", claim_id)
        if current_run.state is RunState.COMPLETED:
            return "noop-completed"
        current_run.state = RunState.COMPLETED
        current_run.finished_at = now()
        current_run.reports = checked_reports
        current_run.tool_calls = tool_calls
        current_run.verdict = verdict
        current_run.overrides = overrides
        current_run.usage = usage
        action = txn.get("actions", action_id)
        if action.state is ActionState.VERIFYING:
            transition(action, DECISION_TO_STATE[verdict.decision], "verdict issued")
            action.verdict = verdict
            if verdict.decision is VerdictDecision.VERIFIED:
                action.verified_at = now()
            txn.put("actions", action)
            result = "decided"
        else:
            current_run.error = f"action is {action.state}; verdict recorded on run only"
            result = "action-not-verifying"
        txn.put("verification_runs", current_run)
        return result

    outcome = store.transaction(finalize)
    if outcome == "noop-completed":
        return outcome

    verdict_event = emit_event(
        store,
        incident_id=run.incident_id,
        action_id=action_id,
        run_id=claim_id,
        type=EventType.VERDICT_ISSUED,
        summary=f"Verdict for {action_id}: {verdict.decision} — {verdict.rationale[:300]}",
        actor="agent:adjudicator" if "ADJUDICATOR_SKIPPED" not in overrides else "system",
        detail={
            "verdict": verdict.model_dump(mode="json"),
            "overrides": overrides,
            "usage": usage,
            "gaps_for_owner": verdict.gaps_for_owner,
        },
        event_id=f"EV-verdict-{claim_id}",
    )
    await notify_event(store, verdict_event)

    if outcome == "decided" and verdict.decision is VerdictDecision.VERIFIED:
        await _maybe_start_watching(store, run.incident_id)
    return f"completed-{verdict.decision.lower()}"
