from collections import defaultdict
from collections.abc import Iterable
from typing import Any, Final

from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db.models import Field as ModelField
from django.db.models import Model
from django.db.models.functions import Lower

from .exceptions import ResolutionError
from .mapping import SELF, ForeignKey, ManyToMany, ModelRef, SyncMapping, read
from .types import Record

BULK_UPDATE_BATCH_SIZE: Final = 1000
_CI_KEY: Final = "_hope_sync_key"


def _norm(value: Any, case_insensitive: bool) -> Any:
    return value.lower() if case_insensitive and isinstance(value, str) else value


class Resolver:
    """Resolves remote references to local rows for one run of one mapping.

    Foreign keys, deferred foreign keys and many-to-many items follow the same rules: a non-empty reference that
    matches no row raises :class:`ResolutionError`; an empty foreign key becomes ``None`` only when the field is
    nullable. Many-to-many lookups are indexed once per run, so rows created by the same run are not seen by them.
    """

    def __init__(self, mapping: SyncMapping[Any]) -> None:
        self.mapping = mapping
        self._indexes: dict[ManyToMany, dict[Any, Any]] = {}
        self._pending: defaultdict[str, list[tuple[Any, Any]]] = defaultdict(list)

    def _remote_value(self, spec: ForeignKey, record: Record) -> Any:
        value = read(record, spec.source, required=spec.required)
        if value is not None and spec.transform is not None:
            value = spec.transform(value)
        return None if value == "" else value

    def _key(self, ref: ModelRef, field: str, value: Any, case_insensitive: bool) -> Any:
        """``value`` as stored in ``ref.field`` (so ``"7"`` matches an integer), for index lookups.

        Returns ``None`` for a value the field cannot hold: it matches no row.
        """
        opts = self.mapping.related_model(ref)._meta
        model_field = opts.pk if field == "pk" else opts.get_field(field)
        if isinstance(model_field, ModelField):
            try:
                value = model_field.to_python(value)
            except ValidationError:
                return None
        return _norm(value, case_insensitive)

    def _link(self, name: str, spec: ForeignKey, value: Any, related: Model | None) -> Model | None:
        """Apply the resolution rules to the row found (or not) for ``value``; shared by regular and deferred keys."""
        if value is None:
            if self.mapping.model._meta.get_field(name).null:
                return None
            raise ResolutionError(f"{name}: empty reference, but the field is not nullable")
        if related is None:
            model = self.mapping.related_model(spec.model)
            raise ResolutionError(f"{name}: {model._meta.object_name} not found ({spec.lookup}={value!r})")
        return related

    def resolve_fk(self, name: str, spec: ForeignKey, record: Record) -> Model | None:
        """Return the related row for ``record``, or ``None`` for an empty value of a nullable field.

        Raises:
            ResolutionError: no row matches the value, or the value is empty and the field is not nullable.
            KeyError: the key is absent and ``spec.required``.

        """
        related = None
        if (value := self._remote_value(spec, record)) is not None:
            model = self.mapping.related_model(spec.model)
            lookup = f"{spec.lookup}__iexact" if spec.case_insensitive else spec.lookup
            try:
                related = model._default_manager.get(**{lookup: value})
            except (ObjectDoesNotExist, ValidationError, ValueError):
                related = None
        return self._link(name, spec, value, related)

    def resolve_values(self, record: Record) -> dict[str, Any]:
        """Build ``update_or_create`` defaults: plain values plus resolved, non-deferred foreign keys."""
        defaults = {name: spec.value(record, name) for name, spec in self.mapping.values}
        for name, spec in self.mapping.foreign_keys:
            defaults[name] = self.resolve_fk(name, spec, record)
        return defaults

    def _index(self, spec: ManyToMany) -> dict[Any, Any]:
        if spec not in self._indexes:
            model = self.mapping.related_model(spec.model)
            self._indexes[spec] = {
                _norm(value, spec.case_insensitive): pk
                for value, pk in model._default_manager.values_list(spec.lookup, "pk")
            }
        return self._indexes[spec]

    def _many_to_many_pks(self, name: str, spec: ManyToMany, items: Iterable[Any]) -> set[Any]:
        index = self._index(spec)
        pks, missing = set(), []
        for item in items:
            value = item
            if spec.item_key is not None:
                if not isinstance(item, dict):
                    missing.append(item)
                    continue
                value = item.get(spec.item_key)
            if value is not None and spec.transform is not None:
                value = spec.transform(value)
            if value is None:
                continue
            if (pk := index.get(self._key(spec.model, spec.lookup, value, spec.case_insensitive))) is None:
                missing.append(value)
            else:
                pks.add(pk)
        if missing:
            model = self.mapping.related_model(spec.model)
            raise ResolutionError(f"{name}: {model._meta.object_name} not found ({spec.lookup} in {missing!r})")
        return pks

    def set_many_to_many(self, instance: Model, record: Record) -> None:
        """Set every many-to-many field of ``instance`` from ``record``.

        Raises:
            ResolutionError: an item matches no row, or is not a dict while ``item_key`` is set. Nothing is set
                for that field.

        """
        for name, spec in self.mapping.many_to_many:
            marker = object()
            if (raw := read(record, spec.source, default=marker)) is marker:
                continue
            manager = getattr(instance, name)
            if not raw:
                manager.clear()
                continue
            manager.set(self._many_to_many_pks(name, spec, raw))

    def defer(self, reference: Any, record: Record) -> None:
        """Remember the deferred links of a saved record, to be applied by :meth:`resolve_deferred`."""
        for name, spec in self.mapping.deferred:
            self._pending[name].append((reference, self._remote_value(spec, record)))

    def _related_rows(self, spec: ForeignKey, values: Iterable[Any]) -> dict[Any, Model]:
        """Rows of ``spec.model`` matching any of ``values``, in one query, keyed like :meth:`_key`."""
        keys = {self._key(spec.model, spec.lookup, value, spec.case_insensitive) for value in values} - {None}
        if not keys:
            return {}
        manager = self.mapping.related_model(spec.model)._default_manager
        if spec.case_insensitive:
            rows = manager.annotate(**{_CI_KEY: Lower(spec.lookup)}).filter(**{f"{_CI_KEY}__in": keys})
        else:
            rows = manager.filter(**{f"{spec.lookup}__in": keys})
        return {_norm(getattr(row, spec.lookup), spec.case_insensitive): row for row in rows}

    def resolve_deferred(self) -> None:
        """Apply the remembered deferred links.

        Per field: one query for the records, one for the related rows and a batched ``bulk_update``.

        The links that can be resolved are saved first. Then, if a record or a non-empty reference was not found,
        or an empty reference points at a non-nullable field, :class:`ResolutionError` is raised with every problem,
        so the run fails and is not registered; the next delta sync fetches the records again.
        """
        owner = self.mapping.model
        reference_id = self.mapping.reference_id
        errors: list[str] = []
        for name, spec in self.mapping.deferred:
            if not (pending := self._pending.pop(name, [])):
                continue
            references = {self._key(SELF, reference_id, reference, False) for reference, _ in pending}
            instances = {
                getattr(row, reference_id): row
                for row in owner._default_manager.filter(**{f"{reference_id}__in": references - {None}})
            }
            related_rows = self._related_rows(spec, (value for _, value in pending if value is not None))
            updates = []
            for reference, value in pending:
                instance = instances.get(self._key(SELF, reference_id, reference, False))
                if instance is None:
                    errors.append(f"{owner._meta.object_name} '{reference}' not found to set '{name}'")
                    continue
                related = None
                if value is not None:
                    related = related_rows.get(self._key(spec.model, spec.lookup, value, spec.case_insensitive))
                try:
                    setattr(instance, name, self._link(name, spec, value, related))
                except ResolutionError as e:
                    errors.append(f"'{reference}': {e}")
                    continue
                updates.append(instance)
            if updates:
                owner._default_manager.bulk_update(updates, fields=[name], batch_size=BULK_UPDATE_BATCH_SIZE)
        if errors:
            raise ResolutionError("\n".join(errors))
