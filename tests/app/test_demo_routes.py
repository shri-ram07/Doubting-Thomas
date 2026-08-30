"""Demo controls: reset clears the scenario and reseeds a blank INC-0417."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

import app.demo as demo_mod
import store as store_pkg
from app.config import get_settings
from app.demo import DEMO_INCIDENT_AGE_DAYS, DEMO_INCIDENT_ID
from app.main import app
from domain.models import Action, ActionState, Incident, IncidentState
from store.fake_store import FakeStore

NOW = datetime(2026, 8, 29, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("SYNC_JOBS", "false")
    monkeypatch.setenv("DEMO_MODE", "true")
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

    monkeypatch.setattr(demo_mod, "enqueue_job", record)
    return jobs


def _populate(store: FakeStore) -> None:
    store.put("incidents", Incident(
        incident_id=DEMO_INCIDENT_ID, title="old", description="old",
        product_id="P-2201", line_id="L3", sop_ids=["SOP-117"],
        opened_at=NOW, state=IncidentState.WATCHING,
    ))
    store.put("actions", Action(
        action_id="ACT-0417-1", incident_id=DEMO_INCIDENT_ID, text="retrain",
        owner="dana", state=ActionState.VERIFIED,
    ))
    store.put("incidents", Incident(
        incident_id="INC-9999", title="untouched", description="other incident",
        product_id="P-1", line_id="L1", sop_ids=[], opened_at=NOW,
    ))


def test_reset_clears_the_scenario_and_reseeds_a_blank_incident(fake_store, enqueued):
    _populate(fake_store)
    client = TestClient(app, follow_redirects=False)

    response = client.post("/demo/reset")

    assert response.status_code == 303
    incident = fake_store.get("incidents", DEMO_INCIDENT_ID)
    assert incident is not None
    assert incident.state is IncidentState.OPEN
    assert fake_store.list("actions", incident_id=DEMO_INCIDENT_ID) == []
    # opened far enough back that the 90-day complaint baseline has history
    assert (NOW - incident.opened_at).days == DEMO_INCIDENT_AGE_DAYS
    # the jobs that incident creation would normally trigger, including the
    # recurrence check that stores the embedding
    assert [path for path, _, _ in enqueued] == [
        "/jobs/derive-incident-plan",
        "/jobs/recurrence-check",
    ]


def test_reset_leaves_other_incidents_alone(fake_store, enqueued):
    _populate(fake_store)
    TestClient(app, follow_redirects=False).post("/demo/reset")
    assert fake_store.get("incidents", "INC-9999") is not None


def test_demo_routes_are_404_when_demo_mode_is_off(fake_store, enqueued, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    client = TestClient(app, follow_redirects=False)
    assert client.post("/demo/reset").status_code == 404
    assert client.post("/demo/complete-training").status_code == 404


def test_complete_training_loads_phase_two_rows(fake_store, monkeypatch):
    loaded: list[tuple] = []
    monkeypatch.setattr(
        "scripts.seed_bigquery.load",
        lambda table, rows, truncate: loaded.append((table, rows, truncate)),
    )
    response = TestClient(app, follow_redirects=False).post("/demo/complete-training")

    assert response.status_code == 303
    (table, rows, truncate) = loaded[0]
    assert table == "training_records" and truncate is False
    # the 8 operators who were stale or missing in phase 1
    assert {r["person_id"] for r in rows} == {f"OP-3{i:02d}" for i in range(7, 15)}
    assert all(r["sop_revision"] == "C" for r in rows)
