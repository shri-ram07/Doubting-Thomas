from __future__ import annotations

from datetime import timedelta

import pytest

import workflows.recurrence as recur_mod
from agents.schemas import ContainmentProposal, Hold, RecurrenceJudgment
from domain.models import EventType, Incident, IncidentState, ReopenReason
from workflows.recurrence import check_recurrence

from .conftest import NOW


def incident(incident_id: str, state: IncidentState, embedding=None, description="luer disconnections") -> Incident:
    return Incident(
        incident_id=incident_id, title="Luer disconnections", description=description,
        product_id="P-2201", line_id="L3", sop_ids=["SOP-117"],
        opened_at=NOW - timedelta(days=10), state=state, embedding=embedding,
    )


@pytest.fixture
def embedder(monkeypatch):
    async def fake_embed(text):
        return [1.0, 0.0]

    monkeypatch.setattr(recur_mod, "embed_text", fake_embed)


async def test_recurrence_links_and_reopens_matched(fake_store, stub_agents, embedder):
    fake_store.put("incidents", incident("INC-0442", IncidentState.OPEN))
    fake_store.put("incidents", incident("INC-0417", IncidentState.WATCHING, embedding=[0.99, 0.01]))
    stub_agents.set(
        "recurrence",
        RecurrenceJudgment(is_recurrence=True, matched_incident_id="INC-0417", rationale="same failure mode"),
    )
    stub_agents.set(
        "containment",
        ContainmentProposal(
            summary="containment", proposed_actions=["a"],
            hold=Hold(recommended=True, scope="L3", rationale="r"), risk_statement="rs",
        ),
    )

    result = await check_recurrence("INC-0442")

    assert result == "recurrence-linked"
    new = fake_store.get("incidents", "INC-0442")
    matched = fake_store.get("incidents", "INC-0417")
    assert new.embedding == [1.0, 0.0]  # embedded and stored
    assert matched.incident_id in new.linked_incident_ids
    assert new.incident_id in matched.linked_incident_ids
    assert matched.state is IncidentState.REOPENED
    assert matched.reopen.reason is ReopenReason.RECURRENCE
    assert fake_store.list("approvals", incident_id="INC-0417")
    new_types = [e.type for e in fake_store.list_events("INC-0442")]
    matched_types = [e.type for e in fake_store.list_events("INC-0417")]
    assert EventType.RECURRENCE_LINKED in new_types
    assert EventType.RECURRENCE_LINKED in matched_types
    assert EventType.INCIDENT_REOPENED in matched_types


async def test_no_candidates_is_noop(fake_store, stub_agents, embedder):
    fake_store.put("incidents", incident("INC-0442", IncidentState.OPEN))
    fake_store.put("incidents", incident("INC-OLD", IncidentState.WATCHING, embedding=[0.0, 1.0]))
    assert await check_recurrence("INC-0442") == "no-candidates"
    assert stub_agents.calls == []


async def test_judge_says_not_recurrence(fake_store, stub_agents, embedder):
    fake_store.put("incidents", incident("INC-0442", IncidentState.OPEN))
    fake_store.put("incidents", incident("INC-0417", IncidentState.WATCHING, embedding=[1.0, 0.0]))
    stub_agents.set("recurrence", RecurrenceJudgment(is_recurrence=False, rationale="different mechanism"))

    assert await check_recurrence("INC-0442") == "not-recurrence"
    assert fake_store.get("incidents", "INC-0417").state is IncidentState.WATCHING


async def test_judge_naming_non_candidate_is_ignored(fake_store, stub_agents, embedder):
    fake_store.put("incidents", incident("INC-0442", IncidentState.OPEN))
    fake_store.put("incidents", incident("INC-0417", IncidentState.WATCHING, embedding=[1.0, 0.0]))
    stub_agents.set(
        "recurrence",
        RecurrenceJudgment(is_recurrence=True, matched_incident_id="INC-HALLUCINATED", rationale="?"),
    )

    assert await check_recurrence("INC-0442") == "invalid-match"
    assert fake_store.get("incidents", "INC-0417").state is IncidentState.WATCHING
    assert fake_store.get("incidents", "INC-0442").linked_incident_ids == []
