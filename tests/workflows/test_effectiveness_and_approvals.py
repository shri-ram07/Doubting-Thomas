from __future__ import annotations

from datetime import timedelta

import pytest

import workflows.effectiveness as eff_mod
from agents.schemas import ContainmentProposal, Hold
from domain.models import (
    Action,
    ActionState,
    ApprovalState,
    CheckState,
    EventType,
    Incident,
    IncidentState,
    ReopenReason,
)
from workflows.approvals import AlreadyDecided, decide_approval
from workflows.effectiveness import run_effectiveness_check

from .conftest import NOW

DAILY = 1300


def proposal() -> ContainmentProposal:
    return ContainmentProposal(
        summary="Hold affected lots; re-verify torque drivers",
        proposed_actions=["100% torque re-verification on L3", "quarantine lots since day 30"],
        hold=Hold(recommended=True, scope="P-2201 lots shipped in the last 30 days", rationale="rate regressed"),
        risk_statement="continued field disconnections",
    )


@pytest.fixture
def watching(fake_store):
    fake_store.put(
        "incidents",
        Incident(
            incident_id="INC-1", title="t", description="d", product_id="P-2201",
            line_id="L3", sop_ids=["SOP-117"], opened_at=NOW - timedelta(days=100),
            state=IncidentState.WATCHING,
        ),
    )
    fake_store.put(
        "actions",
        Action(action_id="ACT-1", incident_id="INC-1", text="retrain", owner="o",
               state=ActionState.VERIFIED, verified_at=NOW),
    )
    return fake_store


@pytest.fixture
def rates(monkeypatch):
    """complaint_rate stub: baseline 12/10k; windows configured per test."""
    windows = {}

    async def fake_complaint_rate(product_id, start, end):
        days = (end - start).days
        key = "baseline" if start < NOW.date() else f"d{days}"
        complaints = windows.get(key, 0)
        units = days * DAILY
        return {
            "complaints": complaints, "units": units,
            "rate_per_10k": complaints / units * 10_000 if units else 0.0,
            "start": start.isoformat(), "end": end.isoformat(),
            "complaint_record_ids": [f"CMP-{i}" for i in range(min(complaints, 3))],
        }

    monkeypatch.setattr(eff_mod, "complaint_rate", fake_complaint_rate)
    return windows


async def test_day30_pass(watching, rates, stub_agents):
    rates.update(baseline=140, d30=31)  # 11.97 vs 7.95/10k
    result = await run_effectiveness_check("INC-1", 30, NOW + timedelta(days=30))
    assert result == "pass"
    check = watching.get("effectiveness_checks", "INC-1-d30")
    assert check.state is CheckState.PASS
    assert watching.get("incidents", "INC-1").state is IncidentState.WATCHING
    assert EventType.CHECK_PASSED in [e.type for e in watching.list_events("INC-1")]


async def test_day60_fail_reopens_and_requests_approval(watching, rates, stub_agents):
    rates.update(baseline=140, d60=101)  # 12.95/10k >= 8.38 threshold
    stub_agents.set("containment", proposal())

    result = await run_effectiveness_check("INC-1", 60, NOW + timedelta(days=60))

    assert result == "fail-reopened"
    incident = watching.get("incidents", "INC-1")
    assert incident.state is IncidentState.REOPENED
    assert incident.reopen.reason is ReopenReason.EFFECTIVENESS_FAILED
    approvals = watching.list("approvals", incident_id="INC-1")
    assert len(approvals) == 1
    assert approvals[0].state is ApprovalState.PENDING
    assert approvals[0].proposal.hold.recommended
    types = [e.type for e in watching.list_events("INC-1")]
    assert EventType.CHECK_FAILED in types
    assert EventType.INCIDENT_REOPENED in types
    assert EventType.APPROVAL_REQUESTED in types


async def test_low_units_skips_and_incident_unchanged(watching, rates, stub_agents, monkeypatch):
    async def tiny_volume(product_id, start, end):
        base = start < NOW.date()
        return {
            "complaints": 140 if base else 1,
            "units": 117000 if base else 500,  # below MIN_UNITS=1000
            "rate_per_10k": 12.0 if base else 20.0,
            "start": start.isoformat(), "end": end.isoformat(),
            "complaint_record_ids": [],
        }

    monkeypatch.setattr(eff_mod, "complaint_rate", tiny_volume)
    result = await run_effectiveness_check("INC-1", 30, NOW + timedelta(days=30))
    assert result == "skipped-low-volume"
    assert watching.get("effectiveness_checks", "INC-1-d30").state is CheckState.SKIPPED
    assert watching.get("incidents", "INC-1").state is IncidentState.WATCHING


async def test_final_window_pass_makes_incident_effective(watching, rates, stub_agents):
    rates.update(baseline=140, d90=80)  # 6.8/10k
    result = await run_effectiveness_check("INC-1", 90, NOW + timedelta(days=90))
    assert result == "pass-effective"
    assert watching.get("incidents", "INC-1").state is IncidentState.EFFECTIVE
    assert EventType.INCIDENT_EFFECTIVE in [e.type for e in watching.list_events("INC-1")]


async def test_duplicate_check_delivery_is_noop(watching, rates, stub_agents):
    rates.update(baseline=140, d30=31)
    await run_effectiveness_check("INC-1", 30, NOW + timedelta(days=30))
    result = await run_effectiveness_check("INC-1", 30, NOW + timedelta(days=30))
    assert result == "noop-pass"


async def test_check_on_non_watching_incident_is_skipped(fake_store, rates, stub_agents):
    fake_store.put(
        "incidents",
        Incident(incident_id="INC-1", title="t", description="d", product_id="P-2201",
                 line_id="L3", sop_ids=[], opened_at=NOW - timedelta(days=100),
                 state=IncidentState.REOPENED),
    )
    result = await run_effectiveness_check("INC-1", 90, NOW + timedelta(days=90))
    assert result == "skipped-not-watching"
    assert fake_store.get("effectiveness_checks", "INC-1-d90").state is CheckState.SKIPPED


async def test_containment_failure_still_reopens_without_approval(watching, rates, stub_agents):
    from agents.run import AgentFailure

    rates.update(baseline=140, d60=101)
    stub_agents.set("containment", AgentFailure("drafter died", [], {}))

    result = await run_effectiveness_check("INC-1", 60, NOW + timedelta(days=60))
    assert result == "fail-reopened"
    assert watching.get("incidents", "INC-1").state is IncidentState.REOPENED
    assert watching.list("approvals", incident_id="INC-1") == []


async def test_approve_places_hold_and_double_decide_refused(watching, rates, stub_agents):
    rates.update(baseline=140, d60=101)
    stub_agents.set("containment", proposal())
    await run_effectiveness_check("INC-1", 60, NOW + timedelta(days=60))
    approval_id = watching.list("approvals", incident_id="INC-1")[0].approval_id

    result = await decide_approval(approval_id, "APPROVED", "do it", "dana")

    assert result == "approved-hold-placed"
    approval = watching.get("approvals", approval_id)
    assert approval.state is ApprovalState.APPROVED
    assert approval.decided_by == "dana"
    events = watching.list_events("INC-1")
    hold = next(e for e in events if e.type is EventType.HOLD_PLACED)
    assert hold.detail["simulated_mes_call"]["operation"] == "place_hold"
    assert EventType.APPROVAL_DECIDED in [e.type for e in events]

    with pytest.raises(AlreadyDecided):
        await decide_approval(approval_id, "REJECTED", "changed my mind", "eve")
    assert watching.get("approvals", approval_id).state is ApprovalState.APPROVED


async def test_reject_approval_places_no_hold(watching, rates, stub_agents):
    rates.update(baseline=140, d60=101)
    stub_agents.set("containment", proposal())
    await run_effectiveness_check("INC-1", 60, NOW + timedelta(days=60))
    approval_id = watching.list("approvals", incident_id="INC-1")[0].approval_id

    assert await decide_approval(approval_id, "REJECTED", "too broad", "dana") == "rejected"
    events = watching.list_events("INC-1")
    assert all(e.type is not EventType.HOLD_PLACED for e in events)


async def test_invalid_decision_rejected(watching):
    with pytest.raises(ValueError, match="APPROVED or REJECTED"):
        await decide_approval("APR-X", "MAYBE", "", "dana")
