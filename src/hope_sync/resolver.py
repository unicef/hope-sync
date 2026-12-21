from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, Final

from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist, ValidationError
from django.db.models import Field as ModelField
from django.db.models import Model
from django.db.models.functions import Lower

from .exceptions import ResolutionError
from .mapping import ForeignKey, ManyToMany, SyncMapping, read
from .types import Record

BULK_UPDATE_BATCH_SIZE: Final = 1000
_CI_KEY: Final = "_hope_sync_key"


_AMBIGUOUS: Final = object()
"""Index entry for a key that matches several rows."""


def _norm(value: Any, case_insensitive: bool) -> Any:
    return value.lower() if case_insensitive and isinstance(value, str) else value


def _build_index(pairs: Iterable[tuple[Any, Any]], case_insensitive: bool) -> dict[Any, Any]:
    """Map each lookup value to its row (or pk); NULL values are left out, duplicates map to ``_AMBIGUOUS``."""
    index: dict[Any, Any] = {}
    for value, item in pairs:
        if value is None:
            continue
        key = _norm(value, case_insensitive)
        index[key] = _AMBIGUOUS if key in index else item
    return index


class Resolver:
    """Resolves remote references to local rows for one run of one mapping.

    Foreign keys, deferred foreign keys and many-to-many items follow the same rules: a non-empty reference that
    matches no row raises :class:`ResolutionError`; an empty foreign key becomes ``None`` only when the field is
    nullable. Many-to-many lookups are indexed once per run, so rows created by the same run are not seen by them.
    """

    def __init__(self, mapping: SyncMapping[Any]) -> None:
        self.mapping = mapping
        self._indexes: dict[str, dict[Any, Any]] = {}
        self._pending: defaultdict[str, list[tuple[Any, Any]]] = defaultdict(list)

    def _remote_value(self, spec: ForeignKey, record: Record) -> Any:
        value = read(record, spec.source, required=spec.required)
        if value is not None and spec.transform is not None:
            value = spec.transform(value)
        return None if value == "" else value

    @staticmethod
    def _key(model: type[Model], field: str, value: Any, case_insensitive: bool) -> Any:
        """``value`` as stored in ``model.field`` (so ``"7"`` matches an integer), for index lookups.

        Returns ``None`` for a value the field cannot hold: it matches no row.
        """
        opts = model._meta
        model_field = opts.pk if field == "pk" else opts.get_field(field)
        if isinstance(model_field, ModelField):
            try:
                value = model_field.to_python(value)
            except ValidationError:
                return None
        return _norm(value, case_insensitive)

    def _find(self, name: str, lookup: str, index: Mapping[Any, Any], value: Any, case_insensitive: bool) -> Any:
        """Return the entry of ``index`` for ``value``, or ``None`` if there is none.

        Raises:
            ResolutionError: several rows match ``value``.

        """
        model = self.mapping.related_model(name)
        if (key := self._key(model, lookup, value, case_insensitive)) is None:
            return None
        if (found := index.get(key)) is _AMBIGUOUS:
            raise ResolutionError(f"{name}: several {model._meta.object_name} rows match ({lookup}={value!r})")
        return found

    def _link(self, name: str, spec: ForeignKey, value: Any, related: Model | None) -> Model | None:
        """Apply the resolution rules to the row found (or not) for ``value``; shared by regular and deferred keys."""
        if value is None:
            if self.mapping.model._meta.get_field(name).null:
                return None
            raise ResolutionError(f"{name}: empty reference, but the field is not nullable")
        if related is None:
            model = self.mapping.related_model(name)
            raise ResolutionError(f"{name}: {model._meta.object_name} not found ({spec.lookup}={value!r})")
        return related

    def resolve_fk(self, name: str, spec: ForeignKey, record: Record) -> Model | None:
        """Return the related row for ``record``, or ``None`` for an empty value of a nullable field.

        Raises:
            ResolutionError: no row or several rows match the value, or the value is empty and the field is not
                nullable.
            KeyError: the key is absent and ``spec.required``.

        """
        related = None
        if (value := self._remote_value(spec, record)) is not None:
            model = self.mapping.related_model(name)
            lookup = f"{spec.lookup}__iexact" if spec.case_insensitive else spec.lookup
            try:
                related = model._default_manager.get(**{lookup: value})
            except (ObjectDoesNotExist, ValidationError, ValueError):
                related = None
            except MultipleObjectsReturned as e:
                raise ResolutionError(
                    f"{name}: several {model._meta.object_name} rows match ({spec.lookup}={value!r})"
                ) from e
        return self._link(name, spec, value, related)

    def resolve_values(self, record: Record) -> dict[str, Any]:
        """Build ``update_or_create`` defaults: plain values plus resolved, non-deferred foreign keys."""
        defaults = {name: spec.value(record, name) for name, spec in self.mapping.values}
        for name, spec in self.mapping.foreign_keys:
            defaults[name] = self.resolve_fk(name, spec, record)
        return defaults

    def _index(self, name: str, spec: ManyToMany) -> dict[Any, Any]:
        if name not in self._indexes:
            model = self.mapping.related_model(name)
            self._indexes[name] = _build_index(
                model._default_manager.values_list(spec.lookup, "pk"), spec.case_insensitive
            )
        return self._indexes[name]

    def _many_to_many_pks(self, name: str, spec: ManyToMany, items: Iterable[Any]) -> set[Any]:
        model = self.mapping.related_model(name)
        index = self._index(name, spec)
        pks, missing = set(), []
        for item in items:
            value = item
            if spec.item_key is not None:
                if not isinstance(item, dict) or spec.item_key not in item:
                    raise ResolutionError(f"{name}: expected an object with '{spec.item_key}', got {item!r}")
                value = item[spec.item_key]
            if value is not None and spec.transform is not None:
                value = spec.transform(value)
            if value is None:
                continue
            if (pk := self._find(name, spec.lookup, index, value, spec.case_insensitive)) is None:
                missing.append(value)
            else:
                pks.add(pk)
        if missing:
            raise ResolutionError(f"{name}: {model._meta.object_name} not found ({spec.lookup} in {missing!r})")
        return pks

    def set_many_to_many(self, instance: Model, record: Record) -> None:
        """Set every many-to-many field of ``instance`` from ``record``.

        A key absent from the record leaves the relation as it is; ``None`` or an empty list clears it.

        Raises:
            ResolutionError: the value is not a list, an item matches no row or several rows, or an item is not a
                dict with ``item_key`` while ``item_key`` is set. Nothing is set for that field.

        """
        for name, spec in self.mapping.many_to_many:
            marker = object()
            if (raw := read(record, spec.source, default=marker)) is marker:
                continue
            manager = getattr(instance, name)
            if raw is None or (isinstance(raw, list | tuple) and not raw):
                manager.clear()
                continue
            if not isinstance(raw, list | tuple):
                raise ResolutionError(f"{name}: expected a list, got {type(raw).__name__}")
            manager.set(self._many_to_many_pks(name, spec, raw))

    def deferred_values(self, record: Record) -> dict[str, Any]:
        """Read and transform the deferred references of ``record``, field name -> value.

        Called inside the record's transaction, so a failing ``transform`` fails the record.
        """
        return {name: self._remote_value(spec, record) for name, spec in self.mapping.deferred}

    def defer(self, reference: Any, values: Mapping[str, Any]) -> None:
        """Remember the deferred links of a saved record (from :meth:`deferred_values`) for :meth:`resolve_deferred`."""
        for name, value in values.items():
            self._pending[name].append((reference, value))

    def _related_rows(self, model: type[Model], spec: ForeignKey, values: Iterable[Any]) -> dict[Any, Model]:
        """Rows of ``model`` matching any of ``values``, in one query, keyed like :meth:`_key`."""
        keys = {self._key(model, spec.lookup, value, spec.case_insensitive) for value in values} - {None}
        if not keys:
            return {}
        manager = model._default_manager
        if spec.case_insensitive:
            rows = manager.annotate(**{_CI_KEY: Lower(spec.lookup)}).filter(**{f"{_CI_KEY}__in": keys})
        else:
            rows = manager.filter(**{f"{spec.lookup}__in": keys})
        return _build_index(((getattr(row, spec.lookup), row) for row in rows), spec.case_insensitive)

    def resolve_deferred(self) -> None:
        """Apply the remembered deferred links.

        Per field: one query for the records, one for the related rows and a batched ``bulk_update``.

        If a record or a non-empty reference was not found, a reference matches several rows, or an empty reference
        points at a non-nullable field, :class:`ResolutionError` is raised with every problem, after the other links
        are written. The engine calls this in a transaction with ``post_sync``, so then nothing is kept, and the
        run fails and is not registered; the next delta sync fetches the records again.
        """
        owner = self.mapping.model
        reference_id = self.mapping.reference_id
        errors: list[str] = []
        for name, spec in self.mapping.deferred:
            if not (pending := self._pending.pop(name, [])):
                continue
            references = {self._key(owner, reference_id, reference, False) for reference, _ in pending}
            instances = {
                getattr(row, reference_id): row
                for row in owner._default_manager.filter(**{f"{reference_id}__in": references - {None}})
            }
            target = self.mapping.related_model(name)
            related_rows = self._related_rows(target, spec, (value for _, value in pending if value is not None))
            updates = []
            for reference, value in pending:
                instance = instances.get(self._key(owner, reference_id, reference, False))
                if instance is None:
                    errors.append(f"{owner._meta.object_name} '{reference}' not found to set '{name}'")
                    continue
                try:
                    related = None
                    if value is not None:
                        related = self._find(name, spec.lookup, related_rows, value, spec.case_insensitive)
                    setattr(instance, name, self._link(name, spec, value, related))
                except ResolutionError as e:
                    errors.append(f"'{reference}': {e}")
                    continue
                updates.append(instance)
            if updates:
                owner._default_manager.bulk_update(updates, fields=[name], batch_size=BULK_UPDATE_BATCH_SIZE)
        if errors:
            raise ResolutionError("\n".join(errors))
