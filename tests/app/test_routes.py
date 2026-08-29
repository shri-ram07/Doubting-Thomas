from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app.ui as ui_mod
import store as store_pkg
from app.config import get_settings
from app.main import app
from domain.models import Action, ActionState, Incident, IncidentState, RunState
from store.fake_store import FakeStore
from tests.workflows.conftest import make_contract

NOW = datetime(2026, 8, 29, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("SYNC_JOBS", "false")
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("JOB_SECRET", "shh")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "")
    monkeypatch.setenv("DEMO_NOW", NOW.isoformat())
    monkeypatch.delenv("UI_USER", raising=False)
    monkeypatch.delenv("UI_PASSWORD", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def fake_store():
    store = FakeStore()
    store_pkg.use_store(store)
    yield store
    store_pkg.use_store(None)


@pytest.fixture
def enqueued(monkeypatch):
    jobs: list[tuple] = []

    async def record(path, body, *, task_name, schedule_time=None):
        jobs.append((path, body, task_name))

    monkeypatch.setattr(ui_mod, "enqueue_job", record)
    return jobs


@pytest.fixture
def client(fake_store, enqueued):
    return TestClient(app, raise_server_exceptions=False)


def seed(fake_store, action_state=ActionState.OPEN):
    fake_store.put(
        "incidents",
        Incident(incident_id="INC-1", title="Luer disconnections", description="d",
                 product_id="P-2201", line_id="L3", sop_ids=["SOP-117"],
                 opened_at=NOW - timedelta(days=100), state=IncidentState.OPEN),
    )
    fake_store.put(
        "actions",
        Action(action_id="ACT-1", incident_id="INC-1", text="retrain", owner="dana",
               state=action_state, contract=make_contract(action_id="ACT-1")),
    )


def test_home_renders(client, fake_store):
    seed(fake_store)
    response = client.get("/")
    assert response.status_code == 200
    assert "INC-1" in response.text


def test_incident_and_action_pages_render(client, fake_store):
    seed(fake_store)
    assert client.get("/incidents/INC-1").status_code == 200
    page = client.get("/actions/ACT-1")
    assert page.status_code == 200
    assert "Mark complete" in page.text
    assert client.get("/incidents/NOPE").status_code == 404


def test_claim_creates_run_and_enqueues_verify(client, fake_store, enqueued):
    seed(fake_store)
    response = client.post("/actions/ACT-1/claim", data={"claimed_by": "dana"}, follow_redirects=False)
    assert response.status_code == 303
    action = fake_store.get("actions", "ACT-1")
    assert action.state is ActionState.CLAIMED
    run = fake_store.get("verification_runs", action.current_claim_id)
    assert run.state is RunState.QUEUED
    assert run.contract_snapshot.action_id == "ACT-1"
    assert enqueued[0][0] == "/jobs/verify-claim"
    assert enqueued[0][2] == f"verify-{action.current_claim_id}"


def test_double_claim_conflicts(client, fake_store):
    seed(fake_store)
    client.post("/actions/ACT-1/claim", data={"claimed_by": "dana"}, follow_redirects=False)
    second = client.post("/actions/ACT-1/claim", data={"claimed_by": "dana"}, follow_redirects=False)
    assert second.status_code == 409


def test_claim_without_contract_conflicts(client, fake_store):
    seed(fake_store)
    action = fake_store.get("actions", "ACT-1")
    action.contract = None
    fake_store.put("actions", action)
    response = client.post("/actions/ACT-1/claim", data={"claimed_by": "dana"}, follow_redirects=False)
    assert response.status_code == 409


def test_resolve_inconclusive(client, fake_store):
    seed(fake_store, action_state=ActionState.INCONCLUSIVE)
    response = client.post(
        "/actions/ACT-1/resolve",
        data={"decision": "VERIFIED", "by": "dana", "note": "checked manually"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    action = fake_store.get("actions", "ACT-1")
    assert action.state is ActionState.VERIFIED
    assert action.verified_at is not None
    # all actions verified -> incident starts WATCHING
    assert fake_store.get("incidents", "INC-1").state is IncidentState.WATCHING


def test_resolve_from_wrong_state_conflicts(client, fake_store):
    seed(fake_store, action_state=ActionState.OPEN)
    response = client.post(
        "/actions/ACT-1/resolve", data={"decision": "VERIFIED", "by": "d"},
        follow_redirects=False,
    )
    assert response.status_code == 409


def test_simulate_check_enqueues_with_as_of(client, fake_store, enqueued):
    seed(fake_store, action_state=ActionState.VERIFIED)
    action = fake_store.get("actions", "ACT-1")
    action.verified_at = NOW
    fake_store.put("actions", action)
    response = client.post(
        "/incidents/INC-1/simulate-check", data={"window_days": "60"}, follow_redirects=False
    )
    assert response.status_code == 303
    path, body, task_name = enqueued[-1]
    assert path == "/jobs/effectiveness-check"
    assert body["window_days"] == 60
    assert body["as_of"] == (NOW + timedelta(days=60)).isoformat()
    assert task_name == "check-INC-1-d60"


def test_create_incident_enqueues_plan_and_recurrence(client, fake_store, enqueued):
    response = client.post(
        "/incidents",
        data={"incident_id": "INC-0442", "title": "t", "description": "d",
              "product_id": "P-2201", "line_id": "L3", "sop_ids": "SOP-117"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert fake_store.get("incidents", "INC-0442") is not None
    assert {job[0] for job in enqueued} == {"/jobs/derive-incident-plan", "/jobs/recurrence-check"}


def test_run_json_and_html(client, fake_store):
    seed(fake_store, action_state=ActionState.CLAIMED)
    from domain.models import VerificationRun

    fake_store.put(
        "verification_runs",
        VerificationRun(claim_id="CLM-9", action_id="ACT-1", incident_id="INC-1",
                        contract_snapshot=make_contract(action_id="ACT-1")),
    )
    as_json = client.get("/runs/CLM-9")
    assert as_json.status_code == 200
    assert as_json.json()["claim_id"] == "CLM-9"
    as_html = client.get("/runs/CLM-9?format=html")
    assert "Verification run" in as_html.text


def test_agents_registry_page(client):
    response = client.get("/agents")
    assert response.status_code == 200
    assert "investigator_training" in response.text


def test_job_routes_require_auth(client):
    response = client.post("/jobs/verify-claim", json={"action_id": "A", "claim_id": "C"})
    assert response.status_code == 401
    response = client.post(
        "/jobs/verify-claim", json={"action_id": "A", "claim_id": "C"},
        headers={"X-Job-Secret": "wrong"},
    )
    assert response.status_code == 401


def test_job_route_bad_payload_is_400(client, fake_store):
    response = client.post(
        "/jobs/verify-claim", json={"action_id": "A", "claim_id": "MISSING"},
        headers={"X-Job-Secret": "shh"},
    )
    assert response.status_code == 400


def test_ui_basic_auth_when_configured(fake_store, enqueued, monkeypatch):
    monkeypatch.setenv("UI_USER", "judge")
    monkeypatch.setenv("UI_PASSWORD", "pw")
    get_settings.cache_clear()
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("judge", "pw")).status_code == 200
    assert client.get("/", auth=("judge", "wrong")).status_code == 401
