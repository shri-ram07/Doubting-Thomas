from __future__ import annotations

from datetime import UTC, datetime

from agents.schemas import Finding, InvestigatorReport, ReportStatus
from domain.citations import verify_citations
from domain.models import ToolCall


def call(record_ids: list[str], agent: str = "training_investigator") -> ToolCall:
    return ToolCall(
        agent=agent,
        tool="get_training_records",
        args={},
        record_ids=record_ids,
        at=datetime(2026, 1, 1, tzinfo=UTC),
        ms=10,
    )


def report(findings: list[Finding], status: ReportStatus = ReportStatus.SATISFIED) -> InvestigatorReport:
    return InvestigatorReport(
        requirement_id="REQ-1",
        investigator="training",
        status=status,
        findings=findings,
        gaps=[],
        summary="s",
    )


def test_clean_citations_pass_through():
    reports = [report([Finding(finding_id="F-1", statement="ok", record_ids=["TR-1", "TR-2"])])]
    calls = [call(["TR-1"]), call(["TR-2", "TR-3"])]
    checked, violations = verify_citations(reports, calls)
    assert violations == []
    assert checked[0].status is ReportStatus.SATISFIED
    assert len(checked[0].findings) == 1


def test_missing_record_id_drops_finding_and_taints_report():
    reports = [
        report(
            [
                Finding(finding_id="F-1", statement="real", record_ids=["TR-1"]),
                Finding(finding_id="F-2", statement="hallucinated", record_ids=["TR-999"]),
            ]
        )
    ]
    checked, violations = verify_citations(reports, [call(["TR-1"])])
    assert checked[0].status is ReportStatus.TAINTED
    assert [f.finding_id for f in checked[0].findings] == ["F-1"]
    assert violations == [
        {
            "requirement_id": "REQ-1",
            "finding_id": "F-2",
            "unverifiable_record_ids": ["TR-999"],
        }
    ]
    # inputs untouched
    assert len(reports[0].findings) == 2
    assert reports[0].status is ReportStatus.SATISFIED


def test_ids_nested_across_many_tool_calls_are_all_visible():
    reports = [
        report([Finding(finding_id="F-1", statement="ok", record_ids=["A-1", "B-2", "C-3"])])
    ]
    calls = [call(["A-1"]), call(["B-1", "B-2"], agent="documents_investigator"), call(["C-3"])]
    checked, violations = verify_citations(reports, calls)
    assert violations == []
    assert checked[0].status is ReportStatus.SATISFIED


def test_partially_matching_finding_is_still_dropped():
    reports = [report([Finding(finding_id="F-1", statement="mix", record_ids=["A-1", "NOPE"])])]
    checked, violations = verify_citations(reports, [call(["A-1"])])
    assert checked[0].findings == []
    assert checked[0].status is ReportStatus.TAINTED
    assert violations[0]["unverifiable_record_ids"] == ["NOPE"]
