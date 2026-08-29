from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from agents.run import AgentFailure
from agents.schemas import ReportStatus, VerdictDecision
from domain.models import ActionState, EventType, IncidentState, RunState, ToolCall
from workflows.verify import verify_claim

from .conftest import NOW, report_for, seed_claim, training_requirement, verdict


def tool_call(record_ids: list[str]) -> ToolCall:
    return ToolCall(
        agent="investigator_training", tool="get_training_records", args={},
        record_ids=record_ids, at=NOW, ms=5,
    )


def event_types(store, incident_id="INC-1") -> list[EventType]:
    return [e.type for e in store.list_events(incident_id)]


async def test_happy_path_verified_and_incident_watching(fake_store, stub_agents):
    _, _, _ = seed_claim(fake_store)
    req = training_requirement()
    stub_agents.set(
        "investigator_training",
        report_for(req, ReportStatus.SATISFIED, record_ids=["TR-1"]),
        [tool_call(["TR-1"])],
    )
    stub_agents.set("adjudicator", verdict(VerdictDecision.VERIFIED, cited=["F-REQ-1"]))

    result = await verify_claim("ACT-1", "CLM-1")

    assert result == "completed-verified"
    action = fake_store.get("actions", "ACT-1")
    assert action.state is ActionState.VERIFIED
    assert action.verified_at is not None
    assert action.verdict.decision is VerdictDecision.VERIFIED
    run = fake_store.get("verification_runs", "CLM-1")
    assert run.state is RunState.COMPLETED
    assert run.usage  # usage accumulated
    assert [c.record_ids for c in run.tool_calls] == [["TR-1"]]
    assert fake_store.get("incidents", "INC-1").state is IncidentState.WATCHING
    types = event_types(fake_store)
    assert EventType.RUN_STARTED in types
    assert EventType.INVESTIGATION_REPORTED in types
    assert EventType.VERDICT_ISSUED in types
    assert EventType.WATCH_STARTED in types


async def test_rejected_with_gaps(fake_store, stub_agents):
    seed_claim(fake_store)
    req = training_requirement()
    stub_agents.set(
        "investigator_training",
        report_for(req, ReportStatus.NOT_SATISFIED, record_ids=["TR-1"],
                   gaps_text=["OP-307 stale rev B", "OP-310 no record"]),
        [tool_call(["TR-1"])],
    )
    stub_agents.set(
        "adjudicator",
        verdict(VerdictDecision.REJECTED, gaps=["retrain OP-307", "train OP-310"]),
    )

    result = await verify_claim("ACT-1", "CLM-1")

    assert result == "completed-rejected"
    action = fake_store.get("actions", "ACT-1")
    assert action.state is ActionState.REJECTED
    assert action.verdict.gaps_for_owner == ["retrain OP-307", "train OP-310"]
    assert fake_store.get("incidents", "INC-1").state is IncidentState.OPEN


async def test_failed_report_gives_deterministic_inconclusive(fake_store, stub_agents):
    seed_claim(fake_store)
    stub_agents.set(
        "investigator_training",
        AgentFailure("investigator exploded", [], {}),
    )
    # adjudicator must NOT be called; not registering it makes any call fail loudly

    result = await verify_claim("ACT-1", "CLM-1")

    assert result == "completed-inconclusive"
    run = fake_store.get("verification_runs", "CLM-1")
    assert run.reports[0].status is ReportStatus.FAILED
    assert "ADJUDICATOR_SKIPPED" in run.overrides
    assert fake_store.get("actions", "ACT-1").state is ActionState.INCONCLUSIVE
    assert all(call[0] != "adjudicator" for call in stub_agents.calls)


async def test_hallucinated_citation_taints_and_overrides(fake_store, stub_agents):
    seed_claim(fake_store)
    req = training_requirement()
    stub_agents.set(
        "investigator_training",
        report_for(req, ReportStatus.SATISFIED, record_ids=["TR-NEVER-FETCHED"]),
        [tool_call(["TR-1"])],  # fetched TR-1, cited TR-NEVER-FETCHED
    )

    result = await verify_claim("ACT-1", "CLM-1")

    assert result == "completed-inconclusive"
    run = fake_store.get("verification_runs", "CLM-1")
    assert run.reports[0].status is ReportStatus.TAINTED
    assert run.reports[0].findings == []
    assert "CITATION_INTEGRITY" in run.overrides
    assert EventType.VERDICT_OVERRIDDEN in event_types(fake_store)
    assert fake_store.get("actions", "ACT-1").state is ActionState.INCONCLUSIVE


async def test_policy_guard_overrides_lying_adjudicator(fake_store, stub_agents):
    seed_claim(fake_store)
    req = training_requirement()
    stub_agents.set(
        "investigator_training",
        report_for(req, ReportStatus.NOT_SATISFIED, record_ids=["TR-1"], gaps_text=["gap"]),
        [tool_call(["TR-1"])],
    )
    stub_agents.set("adjudicator", verdict(VerdictDecision.VERIFIED))

    result = await verify_claim("ACT-1", "CLM-1")

    assert result == "completed-inconclusive"
    run = fake_store.get("verification_runs", "CLM-1")
    assert "ADJUDICATOR_DISAGREEMENT" in run.overrides
    assert run.verdict.decision is VerdictDecision.INCONCLUSIVE
    assert EventType.VERDICT_OVERRIDDEN in event_types(fake_store)


async def test_adjudicator_cited_unknown_findings_are_pruned(fake_store, stub_agents):
    seed_claim(fake_store)
    req = training_requirement()
    stub_agents.set(
        "investigator_training",
        report_for(req, ReportStatus.SATISFIED, record_ids=["TR-1"]),
        [tool_call(["TR-1"])],
    )
    stub_agents.set(
        "adjudicator", verdict(VerdictDecision.VERIFIED, cited=["F-REQ-1", "F-IMAGINED"])
    )

    await verify_claim("ACT-1", "CLM-1")
    run = fake_store.get("verification_runs", "CLM-1")
    assert run.verdict.cited_finding_ids == ["F-REQ-1"]


async def test_duplicate_delivery_is_noop(fake_store, stub_agents):
    seed_claim(fake_store)
    req = training_requirement()
    stub_agents.set(
        "investigator_training",
        report_for(req, ReportStatus.SATISFIED, record_ids=["TR-1"]),
        [tool_call(["TR-1"])],
    )
    stub_agents.set("adjudicator", verdict(VerdictDecision.VERIFIED))

    assert (await verify_claim("ACT-1", "CLM-1")).startswith("completed")
    version_after = fake_store.get("verification_runs", "CLM-1").version
    calls_after = len(stub_agents.calls)

    assert await verify_claim("ACT-1", "CLM-1") == "noop-completed"
    assert fake_store.get("verification_runs", "CLM-1").version == version_after
    assert len(stub_agents.calls) == calls_after


async def test_fresh_running_run_is_noop(fake_store, stub_agents):
    _, _, run = seed_claim(fake_store)
    run.state = RunState.RUNNING
    run.started_at = NOW - timedelta(seconds=30)
    fake_store.put("verification_runs", run)

    assert await verify_claim("ACT-1", "CLM-1") == "noop-running"
    assert stub_agents.calls == []


async def test_stale_running_run_restarts_and_completes(fake_store, stub_agents):
    _, action, run = seed_claim(fake_store)
    action.state = ActionState.VERIFYING
    fake_store.put("actions", action)
    run.state = RunState.RUNNING
    run.started_at = NOW - timedelta(seconds=3600)  # > RUN_STALE_AFTER_S
    run.error = "stale leftovers"
    fake_store.put("verification_runs", run)
    req = training_requirement()
    stub_agents.set(
        "investigator_training",
        report_for(req, ReportStatus.SATISFIED, record_ids=["TR-1"]),
        [tool_call(["TR-1"])],
    )
    stub_agents.set("adjudicator", verdict(VerdictDecision.VERIFIED))

    result = await verify_claim("ACT-1", "CLM-1")

    assert result == "completed-verified"
    final = fake_store.get("verification_runs", "CLM-1")
    assert final.state is RunState.COMPLETED
    assert final.error is None
    assert fake_store.get("actions", "ACT-1").state is ActionState.VERIFIED


async def test_cancelled_action_completes_run_without_transition(fake_store, stub_agents):
    _, action, _ = seed_claim(fake_store)
    action.state = ActionState.CANCELLED
    fake_store.put("actions", action)

    result = await verify_claim("ACT-1", "CLM-1")

    assert result == "noop-action-not-verifiable"
    run = fake_store.get("verification_runs", "CLM-1")
    assert run.state is RunState.COMPLETED
    assert "not verifiable" in run.error
    assert fake_store.get("actions", "ACT-1").state is ActionState.CANCELLED


async def test_unknown_claim_raises(fake_store, stub_agents):
    with pytest.raises(ValueError, match="unknown claim"):
        await verify_claim("ACT-1", "CLM-MISSING")


async def test_incident_not_watching_until_all_siblings_verified(fake_store, stub_agents):
    from domain.models import Action, ActionState

    seed_claim(fake_store)
    fake_store.put(
        "actions",
        Action(action_id="ACT-2", incident_id="INC-1", text="second", owner="o",
               state=ActionState.OPEN),
    )
    req = training_requirement()
    stub_agents.set(
        "investigator_training",
        report_for(req, ReportStatus.SATISFIED, record_ids=["TR-1"]),
        [tool_call(["TR-1"])],
    )
    stub_agents.set("adjudicator", verdict(VerdictDecision.VERIFIED))

    await verify_claim("ACT-1", "CLM-1")
    assert fake_store.get("incidents", "INC-1").state is IncidentState.OPEN
