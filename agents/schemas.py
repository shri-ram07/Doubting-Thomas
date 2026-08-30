"""Typed I/O schemas for every LLM boundary (blueprint §4.7).

Pure Pydantic — no ADK, no google.genai. Prompt files copy the schema
descriptions from these docstrings; do not retype them elsewhere.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def _hide_additional_properties(schema: dict) -> None:
    """Gemini's response_schema rejects `additionalProperties` outright (the Developer
    API 400s on it). Keep extra="forbid" for our own validation of model output, but
    drop the keyword from the advertised JSON schema."""
    schema.pop("additionalProperties", None)


class Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", json_schema_extra=_hide_additional_properties
    )


class ReportStatus(StrEnum):
    SATISFIED = "SATISFIED"
    NOT_SATISFIED = "NOT_SATISFIED"
    UNDETERMINED = "UNDETERMINED"
    FAILED = "FAILED"
    TAINTED = "TAINTED"


class VerdictDecision(StrEnum):
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"
    INCONCLUSIVE = "INCONCLUSIVE"


class EffectivenessScope(Strict):
    product_id: str = Field(description="Product whose outcome data is watched.")


class EffectivenessPlan(Strict):
    metric: Literal["complaint_rate_per_10k"] = Field(
        description="The only supported outcome metric."
    )
    scope: EffectivenessScope
    baseline_days: int = Field(description="Days before incident opening used as baseline.")
    windows: list[int] = Field(description="Post-verification check windows in days, e.g. [30, 60, 90].")


class IncidentPlan(Strict):
    """How the system will judge, from outcome data, whether the incident's fixes worked."""

    effectiveness: EffectivenessPlan
    rationale: str = Field(description="Why this metric and scope prove or disprove the fix.")


class Population(Strict):
    line_id: str = Field(description="Production line whose personnel are in scope.")
    shift: str = Field(description="Shift whose personnel are in scope, e.g. 'night'.")


class TrainingParams(Strict):
    """Parameters for a training-evidence requirement (LMS records)."""

    investigator: Literal["training"] = "training"
    sop_id: str = Field(description="SOP the training must cover.")
    min_revision: str = Field(
        description="Minimum acceptable SOP revision; must be one of the revisions provided in context."
    )
    population: Population
    completed_after: date = Field(
        description="Training completed on or after this date counts (typically the revision's effective date)."
    )
    coverage: Literal["all"] = Field(
        default="all", description="Everyone in the population must comply."
    )


class DocumentParams(Strict):
    """Parameters for a document-evidence requirement (SOP revision content)."""

    investigator: Literal["documents"] = "documents"
    sop_id: str = Field(description="SOP whose revision text is checked.")
    required_changes: list[str] = Field(
        description="Concrete changes the revision text must contain."
    )
    must_be_effective: bool = Field(description="Whether the revision must already be effective.")


class EvidenceRequirement(Strict):
    """One checkable evidence requirement inside an ActionContract."""

    requirement_id: str = Field(description="Stable id unique within the contract, e.g. 'REQ-1'.")
    investigator: Literal["training", "documents"] = Field(
        description="Which investigator gathers this evidence."
    )
    description: str = Field(description="What must be proven, in one sentence.")
    # No Field(discriminator=...): the Vertex AI schema converter in the pinned
    # google-genai/google-adk versions rejects "discriminator"/"oneOf" in a
    # response_schema. Plain union + the cross-check validator below give the
    # same correctness guarantee via Pydantic's smart-union matching.
    params: TrainingParams | DocumentParams
    acceptance: str = Field(description="The condition under which this requirement is SATISFIED.")

    @model_validator(mode="after")
    def _params_match_investigator(self) -> EvidenceRequirement:
        if self.params.investigator != self.investigator:
            raise ValueError(
                f"requirement {self.requirement_id}: params are for "
                f"'{self.params.investigator}' but investigator is '{self.investigator}'"
            )
        return self


class ActionContract(Strict):
    """The evidence that would prove a corrective action is actually done."""

    action_id: str
    intent: str = Field(description="What the action is trying to achieve, in one sentence.")
    requirements: list[EvidenceRequirement] = Field(min_length=1)
    notes: str = Field(default="", description="Assumptions or ambiguities the planner noticed.")


class Finding(Strict):
    """A positive factual observation backed by cited records."""

    finding_id: str = Field(description="Stable id unique within the report, e.g. 'F-1'.")
    statement: str = Field(description="The factual observation.")
    record_ids: list[str] = Field(description="record_id values of the fetched records that support it.")


class Gap(Strict):
    """A concrete piece of missing or insufficient evidence."""

    description: str
    subject_ids: list[str] = Field(
        default_factory=list, description="Ids of the people/documents affected, e.g. person_ids."
    )
    record_ids: list[str] = Field(
        default_factory=list, description="Fetched records that demonstrate the gap, if any."
    )


class InvestigatorReport(Strict):
    """One investigator's reconciliation of evidence against one requirement."""

    requirement_id: str
    investigator: Literal["training", "documents"]
    status: ReportStatus
    findings: list[Finding] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)
    summary: str = Field(description="One-paragraph plain-language summary of what was found.")

    @model_validator(mode="after")
    def _satisfied_findings_cite_records(self) -> InvestigatorReport:
        if self.status is ReportStatus.SATISFIED:
            for finding in self.findings:
                if not finding.record_ids:
                    raise ValueError(
                        f"finding {finding.finding_id} has no record_ids but the report is SATISFIED"
                    )
        return self


class Verdict(Strict):
    """The adjudicator's decision over the contract and all investigator reports."""

    decision: VerdictDecision
    rationale: str
    cited_finding_ids: list[str] = Field(
        default_factory=list, description="finding_id values the decision rests on."
    )
    gaps_for_owner: list[str] = Field(
        default_factory=list,
        description="Concrete items the action owner must fix before reclaiming.",
    )
    confidence: float = Field(ge=0.0, le=1.0)


class RecurrenceJudgment(Strict):
    """Whether a new incident is a recurrence of a previously fixed one."""

    is_recurrence: bool
    matched_incident_id: str | None = Field(
        default=None, description="The prior incident this one recurs, when is_recurrence is true."
    )
    rationale: str

    @model_validator(mode="after")
    def _match_required_when_recurrence(self) -> RecurrenceJudgment:
        if self.is_recurrence and not self.matched_incident_id:
            raise ValueError("is_recurrence is true but matched_incident_id is empty")
        return self


class Hold(Strict):
    recommended: bool
    scope: str = Field(description="What to hold, e.g. a lot range or line.")
    rationale: str


class ContainmentProposal(Strict):
    """Proposed containment after a reopening; a human must approve it."""

    summary: str
    proposed_actions: list[str] = Field(min_length=1)
    hold: Hold
    risk_statement: str


def contract_violations(
    contract: ActionContract, known_revisions: dict[str, list[str]]
) -> list[str]:
    """Code-side validation of a planner-produced contract (never trust the plan).

    known_revisions maps sop_id -> revisions that actually exist in document control.
    """
    violations: list[str] = []
    for req in contract.requirements:
        sop_id = req.params.sop_id
        revisions = known_revisions.get(sop_id)
        if revisions is None:
            violations.append(f"{req.requirement_id}: unknown sop_id {sop_id!r}")
            continue
        if isinstance(req.params, TrainingParams) and req.params.min_revision not in revisions:
            violations.append(
                f"{req.requirement_id}: min_revision {req.params.min_revision!r} "
                f"is not a known revision of {sop_id} (known: {revisions})"
            )
    return violations
