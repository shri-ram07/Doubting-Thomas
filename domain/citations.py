"""Citation integrity: every cited record_id must trace to a fetched record."""

from __future__ import annotations

from agents.schemas import InvestigatorReport, ReportStatus
from domain.models import ToolCall


def verify_citations(
    reports: list[InvestigatorReport], tool_calls: list[ToolCall]
) -> tuple[list[InvestigatorReport], list[dict]]:
    """Drop findings citing records that never appeared in the run's tool outputs.

    Returns (checked_reports, violations). A report that loses a finding is
    marked TAINTED. Reports and findings are never mutated in place.
    """
    fetched: set[str] = set()
    for call in tool_calls:
        fetched.update(call.record_ids)

    checked: list[InvestigatorReport] = []
    violations: list[dict] = []
    for report in reports:
        kept = []
        for finding in report.findings:
            unverifiable = [rid for rid in finding.record_ids if rid not in fetched]
            if unverifiable:
                violations.append(
                    {
                        "requirement_id": report.requirement_id,
                        "finding_id": finding.finding_id,
                        "unverifiable_record_ids": unverifiable,
                    }
                )
            else:
                kept.append(finding)
        if len(kept) < len(report.findings):
            checked.append(
                report.model_copy(update={"findings": kept, "status": ReportStatus.TAINTED})
            )
        else:
            checked.append(report)
    return checked, violations
