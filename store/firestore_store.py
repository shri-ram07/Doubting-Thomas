"""Firestore Store implementation (Native mode, database "(default)")."""

from __future__ import annotations

from typing import Any, Callable, TypeVar

from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from app.config import get_settings
from domain.models import COLLECTION_MODELS, Entity, Event, entity_id
from infra.clock import now
from store import VersionConflict

T = TypeVar("T")


def _dump(entity: Entity) -> dict:
    return entity.model_dump(mode="json")


def _load(collection: str, data: dict) -> Entity:
    return COLLECTION_MODELS[collection].model_validate(data)


class _FsTxn:
    """Buffers writes so all Firestore reads happen before any write."""

    def __init__(self, store: FirestoreStore, txn: firestore.Transaction):
        self._store = store
        self._txn = txn
        self._read_versions: dict[tuple[str, str], int] = {}
        self.writes: list[tuple[str, Entity]] = []

    def _snapshot(self, collection: str, eid: str) -> dict | None:
        ref = self._store._client.collection(collection).document(eid)
        snapshot = ref.get(transaction=self._txn)
        data = snapshot.to_dict() if snapshot.exists else None
        self._read_versions[(collection, eid)] = data["version"] if data else 0
        return data

    def get(self, collection: str, eid: str) -> Entity | None:
        data = self._snapshot(collection, eid)
        return _load(collection, data) if data else None

    def put(self, collection: str, entity: Entity) -> None:
        eid = entity_id(collection, entity)
        if (collection, eid) not in self._read_versions:
            self._snapshot(collection, eid)
        if entity.version != self._read_versions[(collection, eid)]:
            raise VersionConflict(
                f"{collection}/{eid}: version {entity.version} != "
                f"stored {self._read_versions[(collection, eid)]}"
            )
        self.writes.append((collection, entity))


class FirestoreStore:
    def __init__(self, project: str | None = None):
        settings = get_settings()
        self._client = firestore.Client(project=project or settings.google_cloud_project or None)

    def get(self, collection: str, eid: str) -> Entity | None:
        snapshot = self._client.collection(collection).document(eid).get()
        return _load(collection, snapshot.to_dict()) if snapshot.exists else None

    def put(self, collection: str, entity: Entity) -> Entity:
        stored = entity.model_copy()
        stored.version += 1
        stored.updated_at = now()
        if stored.created_at is None:
            existing = self.get(collection, entity_id(collection, entity))
            stored.created_at = existing.created_at if existing else stored.updated_at
        self._client.collection(collection).document(entity_id(collection, stored)).set(_dump(stored))
        return stored

    def list(self, collection: str, **filters: Any) -> list[Entity]:
        query = self._client.collection(collection)
        for field, value in filters.items():
            stored_value = value.value if hasattr(value, "value") else value
            query = query.where(filter=FieldFilter(field, "==", stored_value))
        return [_load(collection, snap.to_dict()) for snap in query.stream()]

    def delete(self, collection: str, eid: str) -> bool:
        ref = self._client.collection(collection).document(eid)
        existed = ref.get().exists
        ref.delete()
        return existed

    def transaction(self, fn: Callable[[_FsTxn], T]) -> T:
        transaction = self._client.transaction()

        @firestore.transactional
        def run(txn: firestore.Transaction) -> T:
            handle = _FsTxn(self, txn)
            result = fn(handle)
            for collection, entity in handle.writes:
                stored = entity.model_copy()
                stored.version += 1
                stored.updated_at = now()
                if stored.created_at is None:
                    stored.created_at = stored.updated_at
                ref = self._client.collection(collection).document(entity_id(collection, stored))
                txn.set(ref, _dump(stored))
            return result

        return run(transaction)

    def append_event(self, event: Event) -> Event:
        return self.put("events", event)

    def list_events(self, incident_id: str) -> list[Event]:
        events = self.list("events", incident_id=incident_id)
        events.sort(key=lambda e: e.at)
        return events
