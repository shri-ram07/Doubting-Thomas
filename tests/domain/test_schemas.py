from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from agents.schemas import (
    ActionContract,
    DocumentParams,
    EvidenceRequirement,
    Finding,
    InvestigatorReport,
    Population,
    RecurrenceJudgment,
    ReportStatus,
    TrainingParams,
    contract_violations,
)


def training_requirement(min_revision: str = "C", sop_id: str = "SOP-117") -> EvidenceRequirement:
    return EvidenceRequirement(
        requirement_id="REQ-1",
        investigator="training",
        description="All L3 night-shift operators trained on rev C",
        params=TrainingParams(
            sop_id=sop_id,
            min_revision=min_revision,
            population=Population(line_id="L3", shift="night"),
            completed_after=date(2026, 7, 10),
        ),
        acceptance="every person in scope has a rev>=C record after the effective date",
    )


def contract(requirement: EvidenceRequirement) -> ActionContract:
    return ActionContract(
        action_id="ACT-0417-1", intent="retrain", requirements=[requirement], notes=""
    )


def test_min_revision_not_in_known_list_is_a_violation():
    violations = contract_violations(contract(training_requirement("Z")), {"SOP-117": ["A", "B", "C"]})
    assert len(violations) == 1
    assert "'Z'" in violations[0]


def test_unknown_sop_id_is_a_violation():
    violations = contract_violations(contract(training_requirement(sop_id="SOP-999")), {"SOP-117": ["A"]})
    assert len(violations) == 1
    assert "SOP-999" in violations[0]


def test_valid_contract_has_no_violations():
    assert contract_violations(contract(training_requirement("C")), {"SOP-117": ["A", "B", "C"]}) == []


def test_document_params_do_not_check_min_revision():
    req = EvidenceRequirement(
        requirement_id="REQ-2",
        investigator="documents",
        description="rev contains torque step",
        params=DocumentParams(sop_id="SOP-117", required_changes=["torque"], must_be_effective=True),
        acceptance="text contains the change and revision is effective",
    )
    assert contract_violations(contract(req), {"SOP-117": ["A"]}) == []


def test_params_discriminator_must_match_investigator():
    with pytest.raises(ValidationError):
        EvidenceRequirement(
            requirement_id="REQ-1",
            investigator="documents",
            description="mismatch",
            params=TrainingParams(
                sop_id="SOP-117",
                min_revision="C",
                population=Population(line_id="L3", shift="night"),
                completed_after=date(2026, 7, 10),
            ),
            acceptance="x",
        )


def test_contract_requires_at_least_one_requirement():
    with pytest.raises(ValidationError):
        ActionContract(action_id="A", intent="i", requirements=[], notes="")


def test_satisfied_report_requires_cited_findings():
    with pytest.raises(ValidationError):
        InvestigatorReport(
            requirement_id="REQ-1",
            investigator="training",
            status=ReportStatus.SATISFIED,
            findings=[Finding(finding_id="F-1", statement="no citation", record_ids=[])],
            summary="s",
        )


def test_not_satisfied_report_allows_uncited_findings():
    report = InvestigatorReport(
        requirement_id="REQ-1",
        investigator="training",
        status=ReportStatus.NOT_SATISFIED,
        findings=[Finding(finding_id="F-1", statement="context", record_ids=[])],
        summary="s",
    )
    assert report.status is ReportStatus.NOT_SATISFIED


def test_recurrence_judgment_requires_match_id_when_true():
    with pytest.raises(ValidationError):
        RecurrenceJudgment(is_recurrence=True, matched_incident_id=None, rationale="r")
    ok = RecurrenceJudgment(is_recurrence=False, matched_incident_id=None, rationale="r")
    assert ok.is_recurrence is False


def test_extra_fields_are_rejected():
    with pytest.raises(ValidationError):
        Finding(finding_id="F-1", statement="s", record_ids=["R-1"], extra_field="nope")
