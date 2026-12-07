import logging
from collections import defaultdict
from typing import Any

from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Model

from .exceptions import ResolutionError, SkipRecordError
from .logs import format_msg
from .mapping import ForeignKey, ManyToMany, SyncMapping, read
from .types import Record

logger = logging.getLogger(__name__)


def _norm(value: Any, case_insensitive: bool) -> Any:
    return value.casefold() if case_insensitive and isinstance(value, str) else value


class Resolver:
    """Resolves remote references to local rows for one run of one mapping.

    Many-to-many lookups are indexed once per run, so rows created by the same run are not seen by them.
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

    def _missing(self, name: str, spec: ForeignKey, value: Any) -> None:
        model = self.mapping.related_model(spec.model)
        message = f"{name}: {model._meta.object_name} not found ({spec.lookup}={value!r})"
        if spec.on_missing == "null":
            return
        if spec.on_missing == "error":
            raise ResolutionError(message)
        raise SkipRecordError(message)

    def resolve_fk(self, name: str, spec: ForeignKey, record: Record) -> Model | None:
        """Return the related row for ``record``; ``None`` for a missing row when ``on_missing="null"``.

        Raises :class:`SkipRecordError` or :class:`ResolutionError` for a missing row, depending on ``on_missing``.
        """
        model = self.mapping.related_model(spec.model)
        if (value := self._remote_value(spec, record)) is not None:
            lookup = f"{spec.lookup}__iexact" if spec.case_insensitive else spec.lookup
            try:
                return model._default_manager.get(**{lookup: value})
            except ObjectDoesNotExist:
                pass
        self._missing(name, spec, value)
        return None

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

    def set_many_to_many(self, instance: Model, record: Record) -> None:
        """Set every many-to-many field of ``instance`` from ``record``."""
        for name, spec in self.mapping.many_to_many:
            marker = object()
            if (raw := read(record, spec.source, default=marker)) is marker:
                continue
            manager = getattr(instance, name)
            if not raw:
                manager.clear()
                continue
            index = self._index(spec)
            pks = set()
            for item in raw:
                value = item
                if spec.item_key is not None:
                    if not isinstance(item, dict):
                        continue
                    value = item.get(spec.item_key)
                if value is not None and spec.transform is not None:
                    value = spec.transform(value)
                if value is not None and (pk := index.get(_norm(value, spec.case_insensitive))) is not None:
                    pks.add(pk)
            manager.set(pks)

    def defer(self, reference: Any, record: Record) -> None:
        """Remember the deferred links of a saved record, to be applied by :meth:`resolve_deferred`."""
        for name, spec in self.mapping.deferred:
            if value := self._remote_value(spec, record):
                self._pending[name].append((reference, value))

    def resolve_deferred(self) -> None:
        """Apply the remembered deferred links, one bulk update per field.

        A missing child or related row is logged and skipped, or the link is set to ``None`` with
        ``on_missing="null"``. Errors listed in ``deferred_errors`` are logged, not raised.
        """
        owner = self.mapping.model
        reference_id = self.mapping.reference_id
        for name, spec in self.mapping.deferred:
            target = self.mapping.related_model(spec.model)
            lookup = f"{spec.lookup}__iexact" if spec.case_insensitive else spec.lookup
            updates = []
            for reference, value in self._pending.pop(name, []):
                try:
                    instance = owner._default_manager.get(**{reference_id: reference})
                except ObjectDoesNotExist:
                    self._log_skip(reference, f"{owner._meta.model_name}: '{reference}' not found to set '{name}'")
                    continue
                try:
                    related = target._default_manager.get(**{lookup: value})
                except ObjectDoesNotExist:
                    self._log_skip(reference, f"{target._meta.model_name} '{value}' not found to set '{name}'")
                    if spec.on_missing != "null":
                        continue
                    related = None
                setattr(instance, name, related)
                updates.append(instance)
            if not updates:
                continue
            try:
                owner._default_manager.bulk_update(updates, fields=[name])
            except spec.deferred_errors as e:
                logger.error(  # noqa: TRY400
                    format_msg(
                        "RECORD_SYNC_FAILURE",
                        reference_id_val="multiple",
                        error=f"Bulk update of '{owner._meta.model_name}.{name}' failed: {e}",
                    )
                )

    @staticmethod
    def _log_skip(reference: Any, error: str) -> None:
        logger.info(format_msg("RECORD_SKIPPED", reference_id_val=reference, error=error))
