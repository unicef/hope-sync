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
            "office": ForeignKey(source="business_area_code", lookup="code"),
            "parent": ForeignKey(source="parent", lookup="hope_id", deferred=True),
            "countries": ManyToMany(source="countries", item_key="iso_code2", lookup="iso_code2",
                                    case_insensitive=True),
        },
    )

The related model of a :class:`ForeignKey` or :class:`ManyToMany` is the one the local model field points at,
read from Django (``Program._meta.get_field("office").related_model``), including relations to the model itself.
"""

import copy
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.db.models import Model

from .types import Options, Record, Stats

type Transform = Callable[[Any], Any]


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

    Resolution rules, the same for regular and deferred keys:

    - a non-empty value that matches no row raises :class:`~hope_sync.ResolutionError`, so the record (or, for a
      deferred key, the run) fails and the delta checkpoint does not advance;
    - an empty value (absent key, ``None``, ``""``, or ``transform`` returning ``None``) sets the key to ``None``
      when the local field is nullable, and raises :class:`~hope_sync.ResolutionError` otherwise.

    To leave records out on purpose, use ``SyncMapping.should_process`` or raise
    :class:`~hope_sync.SkipRecordError` from a hook.

    The related model is the one the local foreign key (or one-to-one) field points at, including the mapped model
    itself (e.g. a tree parent).

    Attributes:
        source: Remote key (or dotted path) holding the reference value.
        lookup: Field of the related model the value is matched against (e.g. ``"hope_id"``, ``"code"``).
        transform: Applied to the remote value before the lookup; returning ``None`` means "empty".
        required: An absent key is a record error (``KeyError``).
        case_insensitive: Match string values ignoring case.
        deferred: Resolve after all records are saved, in bulk. Needed when the related row may arrive later
            in the same sync, e.g. a parent in a tree.

    """

    source: str
    lookup: str
    transform: Transform | None = None
    required: bool = False
    case_insensitive: bool = False
    deferred: bool = False


@dataclass(frozen=True, slots=True)
class ManyToMany:
    """A local many-to-many relation set from a remote list.

    If ``source`` is absent from the record the relation is left untouched; an empty list clears it.
    ``None`` items are ignored. A value that matches no local row, or a non-dict item when ``item_key`` is set,
    raises :class:`~hope_sync.ResolutionError`, so the record is rolled back and counted as failed.

    The related model is the one the many-to-many relation points at. The relation can be a field of the mapped model,
    or the reverse of one declared on the other model with ``related_name`` (the mapping uses that name).

    Attributes:
        source: Remote key (or dotted path) holding the list.
        lookup: Field of the related model the values are matched against.
        item_key: When the list holds dicts, the key to read from each; non-dict items are ignored.
        transform: Applied to each non-``None`` value before matching.
        case_insensitive: Compare string values ignoring case.

    """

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

    def related_model(self, name: str) -> type[Model]:
        """Return the model the local relation field ``name`` points at."""
        related = self.model._meta.get_field(name).related_model
        if not isinstance(related, type):
            raise ValueError(f"Invalid mapping '{self.name}': {name} is not a relation")
        return related

    def validate(self) -> None:
        """Check every field named in the mapping exists and has the right kind. Call once apps are ready.

        A :class:`ForeignKey` must map a local foreign key or one-to-one field and a :class:`ManyToMany` a
        many-to-many relation, forward or reverse (declared on the other model with ``related_name``); their
        ``lookup`` must be a field of the related model.
        """
        opts = self.model._meta
        try:
            opts.get_field(self.reference_id)
            for name, spec in self.fields.items():
                local = opts.get_field(name)
                if isinstance(spec, ForeignKey) and not isinstance(local, models.ForeignKey):
                    raise ValueError(f"Invalid mapping '{self.name}': {name} is not a foreign key")
                if isinstance(spec, ManyToMany) and not local.many_to_many:
                    raise ValueError(f"Invalid mapping '{self.name}': {name} is not a many-to-many field")
                if isinstance(spec, ForeignKey | ManyToMany) and spec.lookup != "pk":
                    self.related_model(name)._meta.get_field(spec.lookup)
        except FieldDoesNotExist as e:
            raise ValueError(f"Invalid mapping '{self.name}': {e}") from e
