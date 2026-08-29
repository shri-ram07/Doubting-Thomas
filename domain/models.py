"""Firestore entities and enums (blueprint §4). Pure — no IO, no LLM."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from agents.schemas import (
    ActionContract,
    ContainmentProposal,
    IncidentPlan,
    InvestigatorReport,
    Verdict,
)


class IncidentState(StrEnum):
    OPEN = "OPEN"
    WATCHING = "WATCHING"
    EFFECTIVE = "EFFECTIVE"
    REOPENED = "REOPENED"


class ActionState(StrEnum):
    PENDING_CONTRACT = "PENDING_CONTRACT"
    CONTRACT_FAILED = "CONTRACT_FAILED"
    OPEN = "OPEN"
    CLAIMED = "CLAIMED"
    VERIFYING = "VERIFYING"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    CANCELLED = "CANCELLED"


class RunState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class CheckState(StrEnum):
    SCHEDULED = "SCHEDULED"
    RUNNING = "RUNNING"
    PASS = "PASS"
    FAIL = "FAIL"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"


class ApprovalState(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class PlanStatus(StrEnum):
    PENDING = "PENDING"
    READY = "READY"
    FAILED = "FAILED"


class ReopenReason(StrEnum):
    EFFECTIVENESS_FAILED = "EFFECTIVENESS_FAILED"
    RECURRENCE = "RECURRENCE"


class EventType(StrEnum):
    INCIDENT_CREATED = "INCIDENT_CREATED"
    PLAN_DERIVED = "PLAN_DERIVED"
    PLAN_FAILED = "PLAN_FAILED"
    ACTION_CREATED = "ACTION_CREATED"
    CONTRACT_DERIVED = "CONTRACT_DERIVED"
    CONTRACT_FAILED = "CONTRACT_FAILED"
    CLAIMED = "CLAIMED"
    RUN_STARTED = "RUN_STARTED"
    INVESTIGATION_REPORTED = "INVESTIGATION_REPORTED"
    VERDICT_ISSUED = "VERDICT_ISSUED"
    VERDICT_OVERRIDDEN = "VERDICT_OVERRIDDEN"
    WATCH_STARTED = "WATCH_STARTED"
    CHECK_PASSED = "CHECK_PASSED"
    CHECK_FAILED = "CHECK_FAILED"
    CHECK_SKIPPED = "CHECK_SKIPPED"
    INCIDENT_REOPENED = "INCIDENT_REOPENED"
    RECURRENCE_LINKED = "RECURRENCE_LINKED"
    APPROVAL_REQUESTED = "APPROVAL_REQUESTED"
    APPROVAL_DECIDED = "APPROVAL_DECIDED"
    HOLD_PLACED = "HOLD_PLACED"
    HUMAN_RESOLVED = "HUMAN_RESOLVED"
    CANCELLED = "CANCELLED"
    INCIDENT_EFFECTIVE = "INCIDENT_EFFECTIVE"


class Entity(BaseModel):
    """Base for every stored document; the store maintains these three fields."""

    created_at: datetime | None = None
    updated_at: datetime | None = None
    version: int = 0


class Reopen(BaseModel):
    reason: ReopenReason
    at: datetime
    detail: dict[str, Any] = Field(default_factory=dict)


class Incident(Entity):
    incident_id: str
    title: str
    description: str
    product_id: str
    line_id: str
    sop_ids: list[str]
    opened_at: datetime
    state: IncidentState = IncidentState.OPEN
    plan: IncidentPlan | None = None
    plan_status: PlanStatus = PlanStatus.PENDING
    embedding: list[float] | None = None
    reopen: Reopen | None = None
    linked_incident_ids: list[str] = Field(default_factory=list)


class Action(Entity):
    action_id: str
    incident_id: str
    text: str
    owner: str
    due_at: datetime | None = None
    state: ActionState = ActionState.PENDING_CONTRACT
    contract: ActionContract | None = None
    contract_status: PlanStatus = PlanStatus.PENDING
    current_claim_id: str | None = None
    verdict: Verdict | None = None
    verified_at: datetime | None = None


class ToolCall(BaseModel):
    """One captured agent tool invocation."""

    agent: str
    tool: str
    args: dict[str, Any]
    record_ids: list[str]
    at: datetime
    ms: int


class VerificationRun(Entity):
    claim_id: str
    action_id: str
    incident_id: str
    state: RunState = RunState.QUEUED
    started_at: datetime | None = None
    finished_at: datetime | None = None
    contract_snapshot: ActionContract
    reports: list[InvestigatorReport] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    verdict: Verdict | None = None
    overrides: list[str] = Field(default_factory=list)
    usage: dict[str, dict[str, int]] = Field(default_factory=dict)
    error: str | None = None


class RateWindow(BaseModel):
    complaints: int
    units: int
    rate_per_10k: float
    start: datetime
    end: datetime


class EffectivenessRule(BaseModel):
    min_improvement: float
    min_units: int


class EffectivenessCheck(Entity):
    check_id: str  # "{incident_id}-d{window_days}"
    incident_id: str
    window_days: int
    as_of: datetime
    state: CheckState = CheckState.SCHEDULED
    baseline: RateWindow | None = None
    observed: RateWindow | None = None
    rule: EffectivenessRule
    result_detail: str = ""


class Approval(Entity):
    approval_id: str
    incident_id: str
    kind: str = "CONTAINMENT"
    proposal: ContainmentProposal
    state: ApprovalState = ApprovalState.PENDING
    decided_by: str | None = None
    decided_at: datetime | None = None
    note: str = ""


class Event(Entity):
    event_id: str
    incident_id: str
    action_id: str | None = None
    run_id: str | None = None
    type: EventType
    at: datetime
    actor: str  # "system" | "agent:<name>" | "human:<name>"
    summary: str
    detail: dict[str, Any] = Field(default_factory=dict)
    notified_at: datetime | None = None


COLLECTION_MODELS: dict[str, type[Entity]] = {
    "incidents": Incident,
    "actions": Action,
    "verification_runs": VerificationRun,
    "effectiveness_checks": EffectivenessCheck,
    "approvals": Approval,
    "events": Event,
}

ID_FIELDS: dict[str, str] = {
    "incidents": "incident_id",
    "actions": "action_id",
    "verification_runs": "claim_id",
    "effectiveness_checks": "check_id",
    "approvals": "approval_id",
    "events": "event_id",
}


def entity_id(collection: str, entity: Entity) -> str:
    return getattr(entity, ID_FIELDS[collection])
