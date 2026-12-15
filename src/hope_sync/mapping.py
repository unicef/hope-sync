"""Declarative description of how remote records become local model rows.

The library never names a concrete model or field: everything comes from a :class:`SyncMapping`.
Example (illustrative names only)::

    SyncMapping(
        name="programs",
        model=Program,
        endpoint=Endpoint("programs", params={"format": "json"}, delta_param="updated_at_after"),
        reference_id="hope_id",
        fields={
            **copy_fields("name", "code", "status"),
            "start": Field("start_date", required=True),
            "office": ForeignKey(Office, source="business_area_code", lookup="code"),
            "parent": ForeignKey(SELF, source="parent", lookup="hope_id", deferred=True),
            "countries": ManyToMany(Country, source="countries", item_key="iso_code2",
                                    lookup="iso_code2", case_insensitive=True),
        },
    )
"""

import copy
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.db.models import Model

from .types import Options, Record, Stats

SELF: Final = "self"
"""Use as ``ForeignKey.model`` for a relation to the mapped model itself (e.g. a tree parent)."""

type ModelRef = type[Model] | str
"""A model class, an ``"app_label.ModelName"`` string, or :data:`SELF`."""

type Transform = Callable[[Any], Any]
type OnMissing = Literal["skip", "null", "error"]


class _Missing:
    def __repr__(self) -> str:
        return "MISSING"


MISSING: Final = _Missing()
"""Marks a :class:`Field` without a default."""


def read(record: Record, source: str, *, required: bool = False, default: Any = MISSING) -> Any:
    """Return ``record[source]``.

    ``source`` may be a dotted path into nested dicts (``"country.iso_code2"``); an exact key wins over the path.
    If the value is absent, raise ``KeyError`` when ``required``, else return ``default`` (``None`` if unset).
    """
    if source in record:
        return record[source]
    node: Any = record
    for part in source.split("."):
        if not isinstance(node, dict) or part not in node:
            if required:
                raise KeyError(source)
            if default is MISSING:
                return None
            return copy.deepcopy(default) if isinstance(default, dict | list | set) else default
        node = node[part]
    return node


@dataclass(frozen=True, slots=True)
class Field:
    """A value copied from the remote record.

    Attributes:
        source: Remote key (or dotted path). Empty means the same name as the local field.
        transform: Applied to the value when it is not ``None`` (type coercion, enum mapping...).
        default: Used when the key is absent from the record. Mutable defaults are copied.
        required: An absent key is a record error (``KeyError``) instead of ``default``.

    """

    source: str = ""
    transform: Transform | None = None
    default: Any = MISSING
    required: bool = False

    def value(self, record: Record, name: str) -> Any:
        value = read(record, self.source or name, required=self.required, default=self.default)
        if value is not None and self.transform is not None:
            value = self.transform(value)
        return value


@dataclass(frozen=True, slots=True)
class ForeignKey:
    """A local foreign key resolved from a remote value.

    Attributes:
        model: The related model (class, ``"app.Model"`` or :data:`SELF`).
        source: Remote key (or dotted path) holding the reference value.
        lookup: Local field of ``model`` the value is matched against (e.g. ``"hope_id"``, ``"code"``).
        transform: Applied to the remote value before the lookup; returning ``None`` means "missing".
        on_missing: What to do when the value is empty or no row matches: ``"error"`` counts the record
            as failed (default), so the run is not registered and a delta sync fetches it again;
            ``"skip"`` skips the record (counted in ``stats["skip"]``); ``"null"`` sets the FK to ``None``.
            Use ``"skip"`` only when a missing row is expected: with delta sync a skipped record is not
            fetched again until it changes on the remote or a full sync runs.
        required: An absent key is a record error (``KeyError``).
        case_insensitive: Match with ``__iexact``.
        deferred: Resolve after all records are saved, in one bulk update. Needed when the related row
            may arrive later in the same sync, e.g. a parent in a tree. ``on_missing`` must be set
            explicitly to ``"skip"`` or ``"null"``; a skipped link is logged and the record keeps its
            current value.
        deferred_errors: Exceptions from the deferred bulk update that are logged instead of raised
            (e.g. ``mptt.exceptions.InvalidMove``).

    """

    model: ModelRef
    source: str
    lookup: str
    transform: Transform | None = None
    on_missing: OnMissing = "error"
    required: bool = False
    case_insensitive: bool = False
    deferred: bool = False
    deferred_errors: tuple[type[Exception], ...] = ()


@dataclass(frozen=True, slots=True)
class ManyToMany:
    """A local many-to-many relation set from a remote list.

    If ``source`` is absent from the record the relation is left untouched; an empty list clears it.
    Values that match no local row are ignored.

    Attributes:
        model: The related model (class or ``"app.Model"``).
        source: Remote key (or dotted path) holding the list.
        lookup: Local field of ``model`` the values are matched against.
        item_key: When the list holds dicts, the key to read from each; non-dict items are ignored.
        transform: Applied to each non-``None`` value before matching.
        case_insensitive: Compare string values case-insensitively.

    """

    model: ModelRef
    source: str
    lookup: str
    item_key: str | None = None
    transform: Transform | None = None
    case_insensitive: bool = False


type FieldSpec = Field | ForeignKey | ManyToMany | str
"""A plain string is shorthand for ``Field(source=<string>)``."""


def copy_fields(*names: str) -> dict[str, Field]:
    """Fields copied as-is, with the same name on both sides."""
    return {name: Field() for name in names}


def delta_date(value: datetime) -> str:
    """Return the ISO date (``YYYY-MM-DD``) of the last sync: the default delta-sync value."""
    return value.date().isoformat()


@dataclass(frozen=True, slots=True)
class Endpoint:
    """Where to fetch records.

    Attributes:
        path: Path passed to the client.
        params: Query parameters sent on every request.
        delta_param: Query parameter for delta sync (e.g. ``"updated_at_after"``). ``None`` means the
            endpoint does not support it and every sync is a full fetch.
        delta_format: Turns the last sync time into the parameter value.

    """

    path: str
    params: Mapping[str, Any] = field(default_factory=dict)
    delta_param: str | None = None
    delta_format: Callable[[datetime], str] = delta_date


@dataclass(frozen=True, slots=True)
class SyncMapping[T: Model]:
    """How one remote endpoint maps onto one local model.

    Attributes:
        name: Unique name, used by the registry and in ``depends_on``.
        model: The local model to upsert.
        endpoint: Where the records come from.
        reference_id: Local field holding the remote id; rows are matched on it.
        fields: Local field name -> spec. See :class:`Field`, :class:`ForeignKey`, :class:`ManyToMany`.
        remote_id: Remote key holding the record id. Records without it are skipped.
        depends_on: Names of mappings that must be synced first (their rows are referenced here).
        should_process: ``(record, options) -> bool``; falsy skips the record silently.
        prepare: ``(record, defaults) -> defaults``, called inside the record's transaction just before the
            upsert, with the resolved field values. Returns the values to save. Use it for checks that need
            the current row (e.g. ``select_for_update``). May raise to fail or skip the record.
        m2m_hook: ``(instance, record)``, called after the row and its many-to-many fields are saved.
        post_process: ``(instance, created)``, called last for each saved record. May raise to fail it.
        post_sync: ``(stats)``, called once after a successful run, after deferred links are resolved.

    """

    name: str
    model: type[T]
    endpoint: Endpoint
    reference_id: str
    fields: Mapping[str, FieldSpec]
    remote_id: str = "id"
    depends_on: tuple[str, ...] = ()
    should_process: Callable[[Record, Options], bool] | None = None
    prepare: Callable[[Record, dict[str, Any]], dict[str, Any]] | None = None
    m2m_hook: Callable[[T, Record], None] | None = None
    post_process: Callable[[T, bool], None] | None = None
    post_sync: Callable[[Stats], None] | None = None

    def __post_init__(self) -> None:
        normalized = {name: Field(spec) if isinstance(spec, str) else spec for name, spec in self.fields.items()}
        object.__setattr__(self, "fields", normalized)
        for name, spec in normalized.items():
            if isinstance(spec, ForeignKey) and spec.deferred and spec.on_missing == "error":
                raise ValueError(
                    f"{self.name}.{name}: a deferred ForeignKey cannot use on_missing='error'; "
                    "set on_missing='skip' or 'null'"
                )

    def _specs[S](self, kind: type[S]) -> Iterator[tuple[str, S]]:
        for name, spec in self.fields.items():
            if isinstance(spec, kind):
                yield name, spec

    @property
    def values(self) -> list[tuple[str, Field]]:
        return list(self._specs(Field))

    @property
    def foreign_keys(self) -> list[tuple[str, ForeignKey]]:
        return [(name, spec) for name, spec in self._specs(ForeignKey) if not spec.deferred]

    @property
    def deferred(self) -> list[tuple[str, ForeignKey]]:
        return [(name, spec) for name, spec in self._specs(ForeignKey) if spec.deferred]

    @property
    def many_to_many(self) -> list[tuple[str, ManyToMany]]:
        return list(self._specs(ManyToMany))

    def related_model(self, ref: ModelRef) -> type[Model]:
        """Resolve a :data:`ModelRef` used in this mapping to a model class."""
        if ref == SELF:
            return self.model
        if isinstance(ref, str):
            return apps.get_model(ref)
        return ref

    def validate(self) -> None:
        """Check every local field and lookup named in the mapping exists. Call once apps are ready."""
        opts = self.model._meta
        try:
            opts.get_field(self.reference_id)
            for name, spec in self.fields.items():
                opts.get_field(name)
                if isinstance(spec, ForeignKey | ManyToMany):
                    self.related_model(spec.model)._meta.get_field(spec.lookup)
        except FieldDoesNotExist as e:
            raise ValueError(f"Invalid mapping '{self.name}': {e}") from e
