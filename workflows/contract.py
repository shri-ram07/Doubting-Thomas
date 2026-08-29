"""W2: derive the evidence contract for a corrective action."""

from __future__ import annotations

import logging

from agents.definitions import render_records
from agents.run import AgentFailure, run_structured
from agents.schemas import ActionContract, contract_violations
from domain.models import Action, ActionState, EventType, Incident, PlanStatus
from domain.transitions import transition
from evidence.docs_tools import get_sop_revisions
from store import get_store
from workflows.common import emit_event

log = logging.getLogger(__name__)


def _planner_input(action: Action, incident: Incident, revision_rows: list[dict]) -> str:
    return (
        "Corrective action to contract:\n"
        f"  action_id: {action.action_id}\n"
        f"  text: {action.text}\n"
        f"  owner: {action.owner}\n"
        "Incident context:\n"
        f"  id: {incident.incident_id}\n"
        f"  title: {incident.title}\n"
        f"  description: {incident.description}\n"
        f"  product_id: {incident.product_id}\n"
        f"  line_id: {incident.line_id}\n"
        f"  sop_ids: {incident.sop_ids}\n"
        "Known SOP revisions (choose min_revision ONLY from these):\n"
        f"{render_records(revision_rows)}\n"
    )


async def derive_action_contract(action_id: str) -> str:
    store = get_store()
    action = store.get("actions", action_id)
    if action is None:
        raise ValueError(f"unknown action {action_id}")
    if action.state is not ActionState.PENDING_CONTRACT:
        return "noop-not-pending"
    incident = store.get("incidents", action.incident_id)
    if incident is None:
        raise ValueError(f"action {action_id} references unknown incident {action.incident_id}")

    revision_rows: list[dict] = []
    known_revisions: dict[str, list[str]] = {}
    error: str | None = None
    usage: dict = {}
    contract: ActionContract | None = None
    try:
        for sop_id in incident.sop_ids:
            rows = await get_sop_revisions(sop_id)
            revision_rows.extend(rows)
            known_revisions[sop_id] = [row["revision"] for row in rows]

        contract, _, usage = await run_structured(
            "planner_action", _planner_input(action, incident, revision_rows), ActionContract
        )
        if contract.action_id != action.action_id:
            contract = contract.model_copy(update={"action_id": action.action_id})
        violations = contract_violations(contract, known_revisions)
        if violations:
            error = "contract validation failed: " + "; ".join(violations)
            contract = None
    except AgentFailure as failure:
        error = str(failure)
        usage = failure.usage
    except Exception as exc:  # BigQuery/tooling errors: fail the derivation, keep state defined
        log.exception("contract derivation errored for %s", action_id)
        error = f"contract derivation errored: {exc}"

    if error is not None or contract is None:
        def fail(txn):
            current = txn.get("actions", action_id)
            if current.state is ActionState.PENDING_CONTRACT:
                transition(current, ActionState.CONTRACT_FAILED, error or "no contract")
            current.contract_status = PlanStatus.FAILED
            txn.put("actions", current)

        store.transaction(fail)
        emit_event(
            store,
            incident_id=action.incident_id,
            action_id=action_id,
            type=EventType.CONTRACT_FAILED,
            summary=f"Evidence contract derivation failed for {action_id}",
            actor="agent:planner_action",
            detail={"error": error, "usage": usage},
            event_id=f"EV-contract-failed-{action_id}-{action.version}",
        )
        return "failed"

    def apply(txn):
        current = txn.get("actions", action_id)
        if current.state is not ActionState.PENDING_CONTRACT:
            return
        current.contract = contract
        current.contract_status = PlanStatus.READY
        transition(current, ActionState.OPEN, "contract derived")
        txn.put("actions", current)

    store.transaction(apply)
    emit_event(
        store,
        incident_id=action.incident_id,
        action_id=action_id,
        type=EventType.CONTRACT_DERIVED,
        summary=(
            f"Evidence contract for {action_id}: "
            + "; ".join(f"{r.requirement_id} ({r.investigator}) {r.description}" for r in contract.requirements)
        ),
        actor="agent:planner_action",
        detail={"contract": contract.model_dump(mode="json"), "usage": usage},
        event_id=f"EV-contract-{action_id}-{action.version}",
    )
    return "ready"
