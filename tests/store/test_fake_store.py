from __future__ import annotations

from datetime import UTC, datetime

import pytest

from domain.models import Action, ActionState, Event, EventType
from store import VersionConflict
from store.fake_store import FakeStore


def make_action(action_id: str = "ACT-1", incident_id: str = "INC-1") -> Action:
    return Action(action_id=action_id, incident_id=incident_id, text="t", owner="o")


def test_put_get_roundtrip_bumps_version_and_timestamps():
    store = FakeStore()
    stored = store.put("actions", make_action())
    assert stored.version == 1
    assert stored.created_at is not None and stored.updated_at is not None
    loaded = store.get("actions", "ACT-1")
    assert loaded is not None
    assert loaded.model_dump() == stored.model_dump()

    again = store.put("actions", loaded)
    assert again.version == 2
    assert again.created_at == stored.created_at


def test_get_missing_returns_none():
    assert FakeStore().get("actions", "NOPE") is None


def test_list_filters_on_fields_and_enums():
    store = FakeStore()
    store.put("actions", make_action("ACT-1", "INC-1"))
    store.put("actions", make_action("ACT-2", "INC-1"))
    store.put("actions", make_action("ACT-3", "INC-2"))
    assert {a.action_id for a in store.list("actions", incident_id="INC-1")} == {"ACT-1", "ACT-2"}
    assert store.list("actions", incident_id="INC-1", state=ActionState.PENDING_CONTRACT)
    assert store.list("actions", state=ActionState.VERIFIED) == []


def test_transaction_commits_writes_with_version_check():
    store = FakeStore()
    store.put("actions", make_action())

    def flip(txn):
        action = txn.get("actions", "ACT-1")
        action.text = "updated"
        txn.put("actions", action)
        return action.action_id

    assert store.transaction(flip) == "ACT-1"
    assert store.get("actions", "ACT-1").text == "updated"
    assert store.get("actions", "ACT-1").version == 2


def test_transaction_rejects_stale_version():
    store = FakeStore()
    stored = store.put("actions", make_action())
    store.put("actions", store.get("actions", "ACT-1"))  # concurrent bump -> v2

    def stale_write(txn):
        txn.put("actions", stored)  # still carries v1

    with pytest.raises(VersionConflict):
        store.transaction(stale_write)
    assert store.get("actions", "ACT-1").version == 2


def test_transaction_create_requires_version_zero():
    store = FakeStore()

    def create(txn):
        txn.put("actions", make_action("ACT-NEW"))

    store.transaction(create)
    assert store.get("actions", "ACT-NEW").version == 1


def test_events_append_and_ordered_listing():
    store = FakeStore()
    t = datetime(2026, 1, 1, tzinfo=UTC)
    for i, hour in enumerate([3, 1, 2]):
        store.append_event(
            Event(
                event_id=f"EV-{i}",
                incident_id="INC-1",
                type=EventType.CLAIMED,
                at=t.replace(hour=hour),
                actor="system",
                summary=f"e{i}",
            )
        )
    store.append_event(
        Event(
            event_id="EV-OTHER",
            incident_id="INC-2",
            type=EventType.CLAIMED,
            at=t,
            actor="system",
            summary="other",
        )
    )
    events = store.list_events("INC-1")
    assert [e.event_id for e in events] == ["EV-1", "EV-2", "EV-0"]


def test_mutating_a_loaded_entity_does_not_leak_into_storage():
    store = FakeStore()
    store.put("actions", make_action())
    loaded = store.get("actions", "ACT-1")
    loaded.text = "mutated locally"
    assert store.get("actions", "ACT-1").text == "t"


def test_delete_removes_the_entity_and_reports_whether_it_existed():
    store = FakeStore()
    store.put("actions", make_action())
    assert store.delete("actions", "ACT-1") is True
    assert store.get("actions", "ACT-1") is None
    assert store.delete("actions", "ACT-1") is False
