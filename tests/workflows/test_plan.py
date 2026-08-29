from __future__ import annotations

from datetime import timedelta

import pytest

from agents.run import AgentFailure
from agents.schemas import EffectivenessPlan, EffectivenessScope, IncidentPlan
from domain.models import EventType, Incident, IncidentState, PlanStatus
from workflows.plan import derive_incident_plan

from .conftest import NOW


@pytest.fixture
def seeded(fake_store):
    fake_store.put(
        "incidents",
        Incident(incident_id="INC-1", title="t", description="d", product_id="P-2201",
                 line_id="L3", sop_ids=["SOP-117"], opened_at=NOW - timedelta(days=100),
                 state=IncidentState.OPEN),
    )
    return fake_store


def plan(product_id="P-2201") -> IncidentPlan:
    return IncidentPlan(
        effectiveness=EffectivenessPlan(
            metric="complaint_rate_per_10k", scope=EffectivenessScope(product_id=product_id),
            baseline_days=90, windows=[30, 60, 90],
        ),
        rationale="complaint rate reveals the failure mode",
    )


async def test_plan_derived(seeded, stub_agents):
    stub_agents.set("planner_incident", plan())
    assert await derive_incident_plan("INC-1") == "ready"
    incident = seeded.get("incidents", "INC-1")
    assert incident.plan_status is PlanStatus.READY
    assert incident.plan.effectiveness.windows == [30, 60, 90]
    assert EventType.PLAN_DERIVED in [e.type for e in seeded.list_events("INC-1")]


async def test_plan_failure_recorded(seeded, stub_agents):
    stub_agents.set("planner_incident", AgentFailure("bad json twice", [], {}))
    assert await derive_incident_plan("INC-1") == "failed"
    assert seeded.get("incidents", "INC-1").plan_status is PlanStatus.FAILED
    assert EventType.PLAN_FAILED in [e.type for e in seeded.list_events("INC-1")]


async def test_plan_scoped_to_wrong_product_fails(seeded, stub_agents):
    stub_agents.set("planner_incident", plan(product_id="P-9999"))
    assert await derive_incident_plan("INC-1") == "failed"
    assert seeded.get("incidents", "INC-1").plan_status is PlanStatus.FAILED


async def test_ready_plan_is_noop(seeded, stub_agents):
    stub_agents.set("planner_incident", plan())
    await derive_incident_plan("INC-1")
    assert await derive_incident_plan("INC-1") == "noop-ready"
    assert len(stub_agents.calls) == 1
