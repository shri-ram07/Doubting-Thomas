from __future__ import annotations

from datetime import UTC, datetime

import pytest

from domain.models import Action, ActionState, Incident, IncidentState
from domain.transitions import (
    ACTION_TRANSITIONS,
    INCIDENT_TRANSITIONS,
    IllegalTransition,
    transition,
)


def make_action(state: ActionState) -> Action:
    return Action(
        action_id="ACT-1", incident_id="INC-1", text="t", owner="o", state=state
    )


def make_incident(state: IncidentState) -> Incident:
    return Incident(
        incident_id="INC-1",
        title="t",
        description="d",
        product_id="P-1",
        line_id="L1",
        sop_ids=["SOP-1"],
        opened_at=datetime(2026, 1, 1, tzinfo=UTC),
        state=state,
    )


@pytest.mark.parametrize("src,dst", sorted(ACTION_TRANSITIONS))
def test_every_allowed_action_edge(src: ActionState, dst: ActionState):
    action = make_action(src)
    transition(action, dst, "test")
    assert action.state is dst


@pytest.mark.parametrize("src,dst", sorted(INCIDENT_TRANSITIONS))
def test_every_allowed_incident_edge(src: IncidentState, dst: IncidentState):
    incident = make_incident(src)
    transition(incident, dst, "test")
    assert incident.state is dst


@pytest.mark.parametrize(
    "src,dst",
    sorted(
        (s, d)
        for s in ActionState
        for d in ActionState
        if (s, d) not in ACTION_TRANSITIONS
    ),
)
def test_every_illegal_action_edge(src: ActionState, dst: ActionState):
    action = make_action(src)
    with pytest.raises(IllegalTransition):
        transition(action, dst, "test")
    assert action.state is src


@pytest.mark.parametrize(
    "src,dst",
    sorted(
        (s, d)
        for s in IncidentState
        for d in IncidentState
        if (s, d) not in INCIDENT_TRANSITIONS
    ),
)
def test_every_illegal_incident_edge(src: IncidentState, dst: IncidentState):
    incident = make_incident(src)
    with pytest.raises(IllegalTransition):
        transition(incident, dst, "test")
    assert incident.state is src


def test_terminal_action_states_cannot_be_cancelled():
    for state in (ActionState.VERIFIED, ActionState.CANCELLED):
        with pytest.raises(IllegalTransition):
            transition(make_action(state), ActionState.CANCELLED, "test")


def test_cross_kind_state_rejected():
    with pytest.raises(IllegalTransition):
        transition(make_action(ActionState.OPEN), IncidentState.WATCHING, "test")
