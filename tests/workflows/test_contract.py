from __future__ import annotations

from datetime import timedelta

import pytest

import workflows.contract as contract_mod
from agents.run import AgentFailure
from domain.models import Action, ActionState, EventType, Incident, IncidentState, PlanStatus
from workflows.contract import derive_action_contract

from .conftest import NOW, make_contract


@pytest.fixture
def seeded(fake_store):
    fake_store.put(
        "incidents",
        Incident(
            incident_id="INC-1", title="t", description="d", product_id="P-2201",
            line_id="L3", sop_ids=["SOP-117"], opened_at=NOW - timedelta(days=100),
            state=IncidentState.OPEN,
        ),
    )
    fake_store.put(
        "actions",
        Action(action_id="ACT-1", incident_id="INC-1", text="Retrain night shift on rev C",
               owner="dana", state=ActionState.PENDING_CONTRACT),
    )
    return fake_store


@pytest.fixture
def revisions(monkeypatch):
    async def fake_get_sop_revisions(sop_id):
        return [
            {"record_id": f"SOPR-{sop_id}-{rev}", "sop_id": sop_id, "revision": rev,
             "effective_date": "2026-07-10", "change_notes": "n"}
            for rev in ("A", "B", "C")
        ]

    monkeypatch.setattr(contract_mod, "get_sop_revisions", fake_get_sop_revisions)


async def test_contract_derived_moves_action_to_open(seeded, revisions, stub_agents):
    stub_agents.set("planner_action", make_contract(action_id="ACT-1"))

    assert await derive_action_contract("ACT-1") == "ready"
    action = seeded.get("actions", "ACT-1")
    assert action.state is ActionState.OPEN
    assert action.contract_status is PlanStatus.READY
    assert action.contract.requirements[0].params.min_revision == "C"
    assert EventType.CONTRACT_DERIVED in [e.type for e in seeded.list_events("INC-1")]


async def test_planner_failure_moves_to_contract_failed(seeded, revisions, stub_agents):
    stub_agents.set("planner_action", AgentFailure("invalid JSON twice", [], {}))

    assert await derive_action_contract("ACT-1") == "failed"
    action = seeded.get("actions", "ACT-1")
    assert action.state is ActionState.CONTRACT_FAILED
    assert action.contract_status is PlanStatus.FAILED
    assert action.contract is None
    assert EventType.CONTRACT_FAILED in [e.type for e in seeded.list_events("INC-1")]


async def test_unknown_min_revision_fails_contract(seeded, stub_agents, monkeypatch):
    async def only_ab(sop_id):
        return [
            {"record_id": f"SOPR-{sop_id}-{rev}", "sop_id": sop_id, "revision": rev,
             "effective_date": "2026-01-01", "change_notes": "n"}
            for rev in ("A", "B")
        ]

    monkeypatch.setattr(contract_mod, "get_sop_revisions", only_ab)
    stub_agents.set("planner_action", make_contract(action_id="ACT-1"))  # asks for rev C

    assert await derive_action_contract("ACT-1") == "failed"
    action = seeded.get("actions", "ACT-1")
    assert action.state is ActionState.CONTRACT_FAILED
    events = seeded.list_events("INC-1")
    failed = next(e for e in events if e.type is EventType.CONTRACT_FAILED)
    assert "min_revision" in failed.detail["error"]


async def test_noop_when_not_pending(seeded, revisions, stub_agents):
    action = seeded.get("actions", "ACT-1")
    action.state = ActionState.OPEN
    seeded.put("actions", action)
    assert await derive_action_contract("ACT-1") == "noop-not-pending"
    assert stub_agents.calls == []


async def test_unknown_action_raises(fake_store, stub_agents):
    with pytest.raises(ValueError, match="unknown action"):
        await derive_action_contract("ACT-MISSING")
