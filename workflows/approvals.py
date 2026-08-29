"""W6: a human decides a containment approval; approval places a (simulated) hold."""

from __future__ import annotations

import logging

from domain.models import ApprovalState, EventType
from infra.clock import now
from store import get_store
from workflows.common import emit_event, notify_event

log = logging.getLogger(__name__)


class AlreadyDecided(Exception):
    pass


async def decide_approval(approval_id: str, decision: str, note: str, by: str) -> str:
    if decision not in (ApprovalState.APPROVED, ApprovalState.REJECTED):
        raise ValueError(f"decision must be APPROVED or REJECTED, got {decision!r}")
    store = get_store()
    approval = store.get("approvals", approval_id)
    if approval is None:
        raise ValueError(f"unknown approval {approval_id}")

    def decide(txn):
        current = txn.get("approvals", approval_id)
        if current.state is not ApprovalState.PENDING:
            raise AlreadyDecided(f"approval {approval_id} already {current.state}")
        current.state = ApprovalState(decision)
        current.decided_by = by
        current.decided_at = now()
        current.note = note
        txn.put("approvals", current)
        return current

    decided = store.transaction(decide)

    emit_event(
        store,
        incident_id=decided.incident_id,
        type=EventType.APPROVAL_DECIDED,
        summary=f"Approval {approval_id} {decided.state} by {by}" + (f": {note}" if note else ""),
        actor=f"human:{by}",
        detail={"decision": str(decided.state), "note": note},
        event_id=f"EV-approval-decided-{approval_id}",
    )
    if decided.state is ApprovalState.APPROVED:
        hold = decided.proposal.hold
        hold_event = emit_event(
            store,
            incident_id=decided.incident_id,
            type=EventType.HOLD_PLACED,
            summary=f"Hold placed for {decided.incident_id}: {hold.scope or 'per approved containment'}",
            detail={
                "simulated_mes_call": {
                    "system": "MES (simulated)",
                    "operation": "place_hold",
                    "scope": hold.scope,
                    "recommended": hold.recommended,
                    "approved_by": by,
                },
                "proposal_summary": decided.proposal.summary,
            },
            event_id=f"EV-hold-{approval_id}",
        )
        await notify_event(store, hold_event)
        return "approved-hold-placed"
    return "rejected"
