from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable


from .types import Record

if TYPE_CHECKING:
    from django.db.models import Model


@runtime_checkable
class Client(Protocol):
    """A remote system that can list records.

    ``get`` must yield every record of ``path``, following pagination itself.
    """

    def get(self, path: str, params: dict[str, Any] | None = None) -> Iterable[Record]: ...


@runtime_checkable
class SyncStore(Protocol):
    """Remembers when each model was last synced successfully. Used for delta sync."""

    def last_sync(self, model: "type[Model]") -> datetime | None: ...

    def register_sync(self, model: "type[Model]", at: datetime) -> None:
        """Record a successful sync of ``model``; ``at`` is when the run started, before any record was fetched."""
        ...


class NullStore:
    """A store that remembers nothing: delta sync always falls back to a full fetch."""

    def last_sync(self, model: "type[Model]") -> datetime | None:
        return None

    def register_sync(self, model: "type[Model]", at: datetime) -> None:
        return None


class InMemoryStore:
    """A store kept in memory, for tests and one-off scripts."""

    def __init__(self) -> None:
        self.dates: dict[str, datetime] = {}

    @staticmethod
    def _key(model: "type[Model]") -> str:
        return model._meta.label_lower

    def last_sync(self, model: "type[Model]") -> datetime | None:
        return self.dates.get(self._key(model))

    def register_sync(self, model: "type[Model]", at: datetime) -> None:
        self.dates[self._key(model)] = at
