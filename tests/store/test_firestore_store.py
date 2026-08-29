"""Opt-in integration test against real Firestore (RUN_GCP_TESTS=1)."""

from __future__ import annotations

import os
import uuid

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_GCP_TESTS") != "1",
    reason="set RUN_GCP_TESTS=1 with GCP credentials to run",
)


def test_firestore_roundtrip_and_transaction():
    from domain.models import Action
    from store.firestore_store import FirestoreStore

    store = FirestoreStore()
    action_id = f"TEST-{uuid.uuid4().hex[:8].upper()}"
    stored = store.put(
        "actions",
        Action(action_id=action_id, incident_id="TEST-INC", text="roundtrip", owner="pytest"),
    )
    assert stored.version == 1

    loaded = store.get("actions", action_id)
    assert loaded is not None and loaded.text == "roundtrip"

    def update(txn):
        action = txn.get("actions", action_id)
        action.text = "transacted"
        txn.put("actions", action)

    store.transaction(update)
    assert store.get("actions", action_id).text == "transacted"
    assert store.get("actions", action_id).version == 2

    # cleanup
    store._client.collection("actions").document(action_id).delete()
