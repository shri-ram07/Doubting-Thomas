from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

import store as store_pkg
from agents.schemas import (
    ActionContract,
    DocumentParams,
    EvidenceRequirement,
    Finding,
    InvestigatorReport,
    Population,
    ReportStatus,
    TrainingParams,
    Verdict,
    VerdictDecision,
)
from app.config import get_settings
from domain.models import Action, ActionState, Incident, IncidentState, VerificationRun
from store.fake_store import FakeStore

NOW = datetime(2026, 8, 29, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def settings_env(monkeypatch):
    monkeypatch.setenv("SYNC_JOBS", "true")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "")
    monkeypatch.setenv("DEMO_NOW", NOW.isoformat())
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def fake_store():
    store = FakeStore()
    store_pkg.use_store(store)
    yield store
    store_pkg.use_store(None)


def training_requirement() -> EvidenceRequirement:
    return EvidenceRequirement(
        requirement_id="REQ-1",
        investigator="training",
        description="All L3 night operators trained on SOP-117 rev C",
        params=TrainingParams(
            sop_id="SOP-117",
            min_revision="C",
            population=Population(line_id="L3", shift="night"),
            completed_after=(NOW - timedelta(days=50)).date(),
        ),
        acceptance="every person compliant",
    )


def documents_requirement() -> EvidenceRequirement:
    return EvidenceRequirement(
        requirement_id="REQ-2",
        investigator="documents",
        description="SOP-117 rev C contains the torque step and is effective",
        params=DocumentParams(
            sop_id="SOP-117", required_changes=["torque verification 0.45 N-m"],
            must_be_effective=True,
        ),
        acceptance="text contains the change",
    )


def make_contract(requirements=None, action_id: str = "ACT-1") -> ActionContract:
    return ActionContract(
        action_id=action_id,
        intent="retrain night shift",
        requirements=requirements or [training_requirement()],
        notes="",
    )


def seed_claim(store, *, requirements=None, action_id="ACT-1", incident_id="INC-1", claim_id="CLM-1"):
    """Incident + claimed action + queued run, as the UI claim route creates them."""
    incident = store.put(
        "incidents",
        Incident(
            incident_id=incident_id, title="Luer disconnections",
            description="Connector disconnections on Cardio-Set 12",
            product_id="P-2201", line_id="L3", sop_ids=["SOP-117"],
            opened_at=NOW - timedelta(days=100), state=IncidentState.OPEN,
        ),
    )
    contract = make_contract(requirements, action_id)
    action = store.put(
        "actions",
        Action(
            action_id=action_id, incident_id=incident_id, text="Retrain operators",
            owner="dana", state=ActionState.CLAIMED, contract=contract,
            current_claim_id=claim_id,
        ),
    )
    run = store.put(
        "verification_runs",
        VerificationRun(
            claim_id=claim_id, action_id=action_id, incident_id=incident_id,
            contract_snapshot=contract,
        ),
    )
    return incident, action, run


def report_for(
    requirement: EvidenceRequirement,
    status: ReportStatus,
    record_ids: list[str] | None = None,
    gaps_text: list[str] | None = None,
) -> InvestigatorReport:
    findings = []
    if record_ids:
        findings = [
            Finding(finding_id=f"F-{requirement.requirement_id}", statement="observed", record_ids=record_ids)
        ]
    from agents.schemas import Gap

    return InvestigatorReport(
        requirement_id=requirement.requirement_id,
        investigator=requirement.investigator,
        status=status,
        findings=findings,
        gaps=[Gap(description=g) for g in (gaps_text or [])],
        summary=f"{requirement.requirement_id} {status}",
    )


def verdict(decision: VerdictDecision, cited: list[str] | None = None, gaps: list[str] | None = None) -> Verdict:
    return Verdict(
        decision=decision, rationale=f"because {decision}",
        cited_finding_ids=cited or [], gaps_for_owner=gaps or [], confidence=0.9,
    )


class StubAgents:
    """Monkeypatch target for run_structured in workflow modules."""

    def __init__(self):
        self.responses: dict[str, object] = {}
        self.tool_calls: dict[str, list] = {}
        self.calls: list[tuple[str, str]] = []
        self.usage = {"stub-model": {"input_tokens": 10, "output_tokens": 5, "calls": 1}}

    def set(self, agent: str, obj, tool_calls: list | None = None):
        self.responses[agent] = obj
        self.tool_calls[agent] = tool_calls or []

    async def __call__(self, agent, input_text, schema, **kwargs):
        self.calls.append((agent, input_text))
        response = self.responses.get(agent)
        if response is None:
            raise AssertionError(f"unexpected agent call: {agent}")
        if isinstance(response, Exception):
            raise response
        return response, list(self.tool_calls.get(agent, [])), dict(self.usage)


@pytest.fixture
def stub_agents(monkeypatch):
    stub = StubAgents()
    for module in ("workflows.verify", "workflows.effectiveness", "workflows.contract",
                   "workflows.plan", "workflows.recurrence"):
        monkeypatch.setattr(f"{module}.run_structured", stub)
    return stub
