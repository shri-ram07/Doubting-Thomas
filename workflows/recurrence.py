"""W5: recurrence check — link a new incident back to its "fixed" predecessor."""

from __future__ import annotations

import logging

from agents.run import AgentFailure, embed_text, run_structured
from agents.schemas import RecurrenceJudgment
from app.config import get_settings
from domain.models import EventType, Incident, IncidentState, ReopenReason
from domain.recurrence import candidates
from store import Store, get_store
from workflows.common import emit_event, notify_event
from workflows.effectiveness import containment_input, reopen_with_containment

log = logging.getLogger(__name__)


def _judge_input(incident: Incident, candidate_incidents: list[tuple[Incident, float]], store: Store) -> str:
    lines = [
        "New incident:",
        f"  id: {incident.incident_id}",
        f"  title: {incident.title}",
        f"  description: {incident.description}",
        f"  product_id: {incident.product_id}  line_id: {incident.line_id}",
        "Prior candidate incidents (semantically similar):",
    ]
    for candidate, score in candidate_incidents:
        lines.append(
            f"- id: {candidate.incident_id} (similarity {score:.2f}) [{candidate.state}]"
        )
        lines.append(f"  title: {candidate.title}")
        lines.append(f"  description: {candidate.description}")
        for action in store.list("actions", incident_id=candidate.incident_id):
            lines.append(f"  action {action.action_id} [{action.state}]: {action.text}")
    return "\n".join(lines) + "\n"


async def check_recurrence(incident_id: str) -> str:
    store = get_store()
    settings = get_settings()
    incident = store.get("incidents", incident_id)
    if incident is None:
        raise ValueError(f"unknown incident {incident_id}")

    if incident.embedding is None:
        embedding = await embed_text(f"{incident.title}\n{incident.description}")

        def save_embedding(txn):
            current = txn.get("incidents", incident_id)
            current.embedding = embedding
            txn.put("incidents", current)

        store.transaction(save_embedding)
        incident = store.get("incidents", incident_id)

    pool = [
        (other.incident_id, other.embedding)
        for state in (IncidentState.WATCHING, IncidentState.EFFECTIVE)
        for other in store.list("incidents", state=state)
        if other.embedding and other.incident_id != incident_id
    ]
    hits = candidates(incident.embedding, pool, settings.similarity_threshold)
    if not hits:
        return "no-candidates"

    candidate_incidents = [
        (store.get("incidents", iid), score) for iid, score in hits
    ]
    try:
        judgment, _, usage = await run_structured(
            "recurrence", _judge_input(incident, candidate_incidents, store), RecurrenceJudgment
        )
    except AgentFailure as failure:
        log.error("recurrence judgment failed for %s: %s", incident_id, failure)
        emit_event(
            store, incident_id=incident_id, type=EventType.PLAN_FAILED,
            summary=f"Recurrence judgment failed for {incident_id}",
            actor="agent:recurrence",
            detail={"error": str(failure), "usage": failure.usage},
            event_id=f"EV-recur-failed-{incident_id}",
        )
        return "failed"

    if not judgment.is_recurrence:
        return "not-recurrence"
    matched_id = judgment.matched_incident_id
    if matched_id not in {iid for iid, _ in hits}:
        log.warning(
            "recurrence judge named %s which is not a candidate for %s; ignoring",
            matched_id, incident_id,
        )
        return "invalid-match"

    def link(txn):
        new = txn.get("incidents", incident_id)
        matched = txn.get("incidents", matched_id)
        if matched_id not in new.linked_incident_ids:
            new.linked_incident_ids.append(matched_id)
        if incident_id not in matched.linked_incident_ids:
            matched.linked_incident_ids.append(incident_id)
        txn.put("incidents", new)
        txn.put("incidents", matched)

    store.transaction(link)
    for iid, other in ((incident_id, matched_id), (matched_id, incident_id)):
        link_event = emit_event(
            store, incident_id=iid, type=EventType.RECURRENCE_LINKED,
            summary=f"Recurrence: {incident_id} matches previously fixed {matched_id} — {judgment.rationale[:200]}",
            actor="agent:recurrence",
            detail={"linked_incident_id": other, "rationale": judgment.rationale, "usage": usage},
            event_id=f"EV-recur-{incident_id}-{iid}",
        )
        await notify_event(store, link_event)

    await reopen_with_containment(
        store,
        matched_id,
        ReopenReason.RECURRENCE,
        {"recurred_as": incident_id, "rationale": judgment.rationale},
        lambda inc: containment_input(
            inc,
            f"failure mode recurred as {incident_id}: {incident.description[:300]}",
            f"recurrence of {matched_id}'s failure mode in new incident {incident_id}",
        ),
        key=f"recur-{matched_id}-{incident_id}",
    )
    return "recurrence-linked"
