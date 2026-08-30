"""In-memory Store implementation with the same version-check semantics."""

from __future__ import annotations

import copy
from typing import Any, Callable, TypeVar

from domain.models import COLLECTION_MODELS, Entity, Event, entity_id
from infra.clock import now
from store import VersionConflict

T = TypeVar("T")


def _dump(entity: Entity) -> dict:
    return entity.model_dump(mode="json")


def _load(collection: str, data: dict) -> Entity:
    return COLLECTION_MODELS[collection].model_validate(data)


class _FakeTxn:
    def __init__(self, store: FakeStore):
        self._store = store
        self.writes: list[tuple[str, Entity]] = []

    def get(self, collection: str, eid: str) -> Entity | None:
        return self._store.get(collection, eid)

    def put(self, collection: str, entity: Entity) -> None:
        current = self._store._data.get(collection, {}).get(entity_id(collection, entity))
        current_version = current["version"] if current else 0
        if entity.version != current_version:
            raise VersionConflict(
                f"{collection}/{entity_id(collection, entity)}: "
                f"version {entity.version} != stored {current_version}"
            )
        self.writes.append((collection, entity))


class FakeStore:
    def __init__(self) -> None:
        self._data: dict[str, dict[str, dict]] = {}

    def get(self, collection: str, eid: str) -> Entity | None:
        data = self._data.get(collection, {}).get(eid)
        return _load(collection, copy.deepcopy(data)) if data else None

    def put(self, collection: str, entity: Entity) -> Entity:
        stored = entity.model_copy()
        stored.version += 1
        stored.updated_at = now()
        if stored.created_at is None:
            existing = self._data.get(collection, {}).get(entity_id(collection, entity))
            stored.created_at = (
                _load(collection, existing).created_at if existing else stored.updated_at
            )
        self._data.setdefault(collection, {})[entity_id(collection, stored)] = _dump(stored)
        return stored

    def list(self, collection: str, **filters: Any) -> list[Entity]:
        results = []
        for data in self._data.get(collection, {}).values():
            if all(data.get(field) == _json_value(value) for field, value in filters.items()):
                results.append(_load(collection, copy.deepcopy(data)))
        return results

    def delete(self, collection: str, eid: str) -> bool:
        return self._data.get(collection, {}).pop(eid, None) is not None

    def transaction(self, fn: Callable[[_FakeTxn], T]) -> T:
        txn = _FakeTxn(self)
        result = fn(txn)
        for collection, entity in txn.writes:
            self.put(collection, entity)
        return result

    def append_event(self, event: Event) -> Event:
        return self.put("events", event)

    def list_events(self, incident_id: str) -> list[Event]:
        events = self.list("events", incident_id=incident_id)
        events.sort(key=lambda e: e.at)
        return events


def _json_value(value: Any) -> Any:
    """Match how values look in stored JSON-mode dicts (enums -> str)."""
    if hasattr(value, "value"):
        return value.value
    return value
