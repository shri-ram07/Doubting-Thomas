"""The only allowed state transitions, as one table each (blueprint §5.1–5.2).

Every state change in the system goes through transition(); workflows call it
inside a store transaction that checks the entity version.
"""

from __future__ import annotations

from domain.models import Action, ActionState, Incident, IncidentState


class IllegalTransition(Exception):
    def __init__(self, entity_kind: str, entity_id: str, current: str, to: str, reason: str):
        self.entity_kind = entity_kind
        self.entity_id = entity_id
        self.current = current
        self.to = to
        self.reason = reason
        super().__init__(
            f"{entity_kind} {entity_id}: illegal transition {current} -> {to} ({reason})"
        )


ACTION_TERMINAL: frozenset[ActionState] = frozenset(
    {ActionState.VERIFIED, ActionState.CANCELLED}
)

ACTION_TRANSITIONS: frozenset[tuple[ActionState, ActionState]] = frozenset(
    {
        (ActionState.PENDING_CONTRACT, ActionState.OPEN),
        (ActionState.PENDING_CONTRACT, ActionState.CONTRACT_FAILED),
        (ActionState.CONTRACT_FAILED, ActionState.PENDING_CONTRACT),
        (ActionState.OPEN, ActionState.CLAIMED),
        (ActionState.REJECTED, ActionState.CLAIMED),
        (ActionState.CLAIMED, ActionState.VERIFYING),
        (ActionState.VERIFYING, ActionState.VERIFIED),
        (ActionState.VERIFYING, ActionState.REJECTED),
        (ActionState.VERIFYING, ActionState.INCONCLUSIVE),
        (ActionState.INCONCLUSIVE, ActionState.VERIFIED),
        (ActionState.INCONCLUSIVE, ActionState.REJECTED),
    }
    | {(s, ActionState.CANCELLED) for s in ActionState if s not in ACTION_TERMINAL}
)

INCIDENT_TRANSITIONS: frozenset[tuple[IncidentState, IncidentState]] = frozenset(
    {
        (IncidentState.OPEN, IncidentState.WATCHING),
        (IncidentState.WATCHING, IncidentState.EFFECTIVE),
        (IncidentState.WATCHING, IncidentState.REOPENED),
        (IncidentState.EFFECTIVE, IncidentState.REOPENED),
        (IncidentState.REOPENED, IncidentState.OPEN),
    }
)


def transition(entity: Action | Incident, to: ActionState | IncidentState, reason: str) -> None:
    """Move entity.state to `to` or raise IllegalTransition. Mutates in place."""
    if isinstance(entity, Action):
        if not isinstance(to, ActionState) or (entity.state, to) not in ACTION_TRANSITIONS:
            raise IllegalTransition("action", entity.action_id, entity.state, str(to), reason)
    elif isinstance(entity, Incident):
        if not isinstance(to, IncidentState) or (entity.state, to) not in INCIDENT_TRANSITIONS:
            raise IllegalTransition("incident", entity.incident_id, entity.state, str(to), reason)
    else:
        raise TypeError(f"transition() does not manage {type(entity).__name__}")
    entity.state = to
