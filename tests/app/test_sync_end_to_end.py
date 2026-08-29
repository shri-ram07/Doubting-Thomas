"""Full wiring through HTTP with SYNC_JOBS=true: claim -> inline verify -> verdict."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import store as store_pkg
from app.config import get_settings
from app.main import app
from domain.models import Action, ActionState, Incident, IncidentState, RunState
from store.fake_store import FakeStore
from tests.workflows.conftest import StubAgents, make_contract, report_for, training_requirement, verdict

NOW = datetime(2026, 8, 29, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("SYNC_JOBS", "true")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "")
    monkeypatch.setenv("DEMO_NOW", NOW.isoformat())
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_claim_runs_verification_inline_and_rejects(monkeypatch):
    store = FakeStore()
    store_pkg.use_store(store)
    try:
        store.put(
            "incidents",
            Incident(incident_id="INC-1", title="t", description="d", product_id="P-2201",
                     line_id="L3", sop_ids=["SOP-117"], opened_at=NOW - timedelta(days=100),
                     state=IncidentState.OPEN),
        )
        store.put(
            "actions",
            Action(action_id="ACT-1", incident_id="INC-1", text="retrain", owner="dana",
                   state=ActionState.OPEN, contract=make_contract(action_id="ACT-1")),
        )
        from agents.schemas import ReportStatus, VerdictDecision
        from domain.models import ToolCall

        stub = StubAgents()
        req = training_requirement()
        stub.set(
            "investigator_training",
            report_for(req, ReportStatus.NOT_SATISFIED, record_ids=["TR-1"], gaps_text=["OP-307 missing"]),
            [ToolCall(agent="investigator_training", tool="get_training_records", args={},
                      record_ids=["TR-1"], at=NOW, ms=3)],
        )
        stub.set("adjudicator", verdict(VerdictDecision.REJECTED, gaps=["train OP-307"]))
        monkeypatch.setattr("workflows.verify.run_structured", stub)

        client = TestClient(app, follow_redirects=False)
        response = client.post("/actions/ACT-1/claim", data={"claimed_by": "dana"})
        assert response.status_code == 303

        action = store.get("actions", "ACT-1")
        assert action.state is ActionState.REJECTED
        run = store.get("verification_runs", action.current_claim_id)
        assert run.state is RunState.COMPLETED
        assert run.verdict.decision is VerdictDecision.REJECTED

        page = client.get("/actions/ACT-1")
        assert "REJECTED" in page.text and "train OP-307" in page.text
    finally:
        store_pkg.use_store(None)
