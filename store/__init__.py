"""Store interface: the only way state is read or written.

Two implementations: FirestoreStore (production) and FakeStore (tests).
Entities are persisted as JSON-mode dicts (timestamps as UTC ISO-8601 strings,
enums as strings) per blueprint §4.
"""

from __future__ import annotations

from typing import Any, Callable, Protocol, TypeVar

from domain.models import Entity, Event

T = TypeVar("T")


class VersionConflict(Exception):
    """The entity changed since it was read; the transaction must not commit."""


class StoreTxn(Protocol):
    def get(self, collection: str, entity_id: str) -> Entity | None: ...

    def put(self, collection: str, entity: Entity) -> None:
        """Write with optimistic concurrency: entity.version must match storage."""


class Store(Protocol):
    def get(self, collection: str, entity_id: str) -> Entity | None: ...

    def put(self, collection: str, entity: Entity) -> Entity:
        """Create or update; bumps version, sets created_at/updated_at. Returns the stored entity."""

    def list(self, collection: str, **filters: Any) -> list[Entity]:
        """Equality filters on top-level fields."""

    def delete(self, collection: str, entity_id: str) -> bool:
        """Remove one entity. Returns True if it existed. Demo reset only."""

    def transaction(self, fn: Callable[[StoreTxn], T]) -> T: ...

    def append_event(self, event: Event) -> Event: ...

    def list_events(self, incident_id: str) -> list[Event]:
        """Events for an incident, oldest first."""


_store: Store | None = None


def get_store() -> Store:
    global _store
    if _store is None:
        from store.firestore_store import FirestoreStore

        _store = FirestoreStore()
    return _store


def use_store(store: Store | None) -> None:
    """Override the process-wide store (tests, demo scripts)."""
    global _store
    _store = store
