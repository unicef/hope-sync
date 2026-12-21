import logging
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, nullcontext
from typing import Any, Final

from django.core.cache import DEFAULT_CACHE_ALIAS, cache, caches
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, transaction
from django.utils import timezone

from .exceptions import ResolutionError, SkipRecordError, SyncError
from .logs import format_msg
from .mapping import SyncMapping
from .protocols import Client, NullStore, SyncStore
from .resolver import Resolver
from .types import Options, Record, Stats, new_stats

logger = logging.getLogger(__name__)

type LockFactory = Callable[[str], AbstractContextManager[Any]]

DEFAULT_RECORD_ERRORS: Final[tuple[type[Exception], ...]] = (
    DatabaseError,
    KeyError,
    AttributeError,
    ValueError,
    TypeError,
    ResolutionError,
)
"""Exceptions that fail a single record: collected in ``stats["errors"]`` and raised at the end of the run."""


def cache_lock(key: str) -> AbstractContextManager[Any]:
    """Lock with ``cache.lock`` (e.g. django-redis, python-redis-lock).

    Raises:
        ImproperlyConfigured: the default cache backend has no ``lock()`` (e.g. Django's LocMem, Memcached or
            RedisCache), so two runs of the same model could overlap. Pass another ``lock`` to the engine, or
            :func:`no_lock` to run without one on purpose.

    """
    lock = getattr(cache, "lock", None)
    if not callable(lock):
        backend = type(caches[DEFAULT_CACHE_ALIAS]).__name__
        raise ImproperlyConfigured(
            f"The cache backend {backend} has no lock(), so syncs of the same model could run at the same time. "
            "Pass `lock=` to SyncEngine (e.g. hope_sync.no_lock to run without a lock on purpose)."
        )
    context: AbstractContextManager[Any] = lock(key)
    return context


def no_lock(key: str) -> AbstractContextManager[Any]:
    """Run without a lock. Use it only when runs of the same model can never overlap (e.g. tests)."""
    return nullcontext()


class SyncEngine:
    """Fetches records from a :class:`Client` and upserts them according to a :class:`SyncMapping`.

    Args:
        client: The remote system.
        store: Last-sync bookkeeping for delta sync. Default: none, so delta sync fetches everything.
        source: Name of the remote system, used in log messages.
        lock: Factory for the per-model lock held during a run. Default: :func:`cache_lock`, which needs a
            cache backend with ``lock()``; pass :func:`no_lock` to run without a lock on purpose.
        lock_prefix: Prefix of the lock key; the key is ``"<prefix>:<model_name>"``.
        remote_errors: Exceptions the client raises for API failures. They abort the run with ``error_class``.
        record_errors: Exceptions that fail a single record. See :data:`DEFAULT_RECORD_ERRORS`. A
            :class:`SyncError` (including ``error_class``) raised while processing a record always fails only
            that record.
        error_class: Raised when a run fails. Must be :class:`SyncError` or a subclass.

    """

    def __init__(  # noqa: PLR0913
        self,
        client: Client,
        store: SyncStore | None = None,
        *,
        source: str = "remote",
        lock: LockFactory = cache_lock,
        lock_prefix: str = "hope-sync",
        remote_errors: tuple[type[Exception], ...] = (),
        record_errors: tuple[type[Exception], ...] = DEFAULT_RECORD_ERRORS,
        error_class: type[SyncError] = SyncError,
    ) -> None:
        self.client = client
        self.store = store or NullStore()
        self.source = source
        self.lock = lock
        self.lock_prefix = lock_prefix
        self.remote_errors = remote_errors
        self.record_errors: tuple[type[Exception], ...] = (*record_errors, SyncError)
        self.error_class = error_class

    def params(self, mapping: SyncMapping[Any], delta: bool = False) -> dict[str, Any]:
        """Query parameters for ``mapping``; with ``delta``, limited to records changed since the last sync."""
        endpoint = mapping.endpoint
        params = dict(endpoint.params)
        if delta and endpoint.delta_param and (last := self.store.last_sync(mapping.model)):
            params[endpoint.delta_param] = endpoint.delta_format(last)
        return params

    def _fetch(self, path: str, params: dict[str, Any], stats: Stats) -> Iterator[Record]:
        try:
            yield from self.client.get(path, params)
        except self.remote_errors as e:
            error = format_msg("REMOTE_API_FAILURE", path=path, error=str(e))
            stats["errors"].append(error)
            logger.error(error)  # noqa: TRY400
            raise self.error_class(error) from e

    def run(
        self,
        mapping: SyncMapping[Any],
        *,
        delta: bool = False,
        options: Options | None = None,
        stats: Stats | None = None,
    ) -> Stats:
        """Sync one mapping.

        For each record: skip it if ``should_process`` rejects it; fail it if it has no remote id; otherwise,
        in one transaction, resolve its field values and deferred references, call ``prepare``, upsert the row
        on ``reference_id``, set its many-to-many fields, then call ``m2m_hook`` and ``post_process``. A
        :class:`SkipRecordError` skips the record (logged); a ``record_errors`` exception is collected.

        After the loop, if any error was collected, ``error_class`` is raised and the sync is not
        registered. Otherwise deferred links are resolved and ``post_sync`` is called, in one transaction:
        if a deferred link cannot be resolved, both are rolled back (the records stay saved), ``error_class``
        is raised and the sync is not registered. Otherwise the sync is registered in the store.

        The checkpoint registered is the time the run started, taken under the lock before anything is
        fetched, so a remote change made while the run is in progress is fetched again by the next delta
        sync. The delta parameters are also built under the lock, from the latest checkpoint.

        Returns:
            Counts of added, updated and skipped rows; ``errors`` is empty.

        """
        mapping.validate()
        model = mapping.model
        model_name = model._meta.model_name
        options = options or {}
        stats = stats if stats is not None else new_stats()
        stats.setdefault("skip", 0)
        resolver = Resolver(mapping)

        with self.lock(f"{self.lock_prefix}:{model_name}"):
            started = timezone.now()
            params = self.params(mapping, delta)
            logger.info(format_msg("SYNC_START", entity=model_name, source=self.source))
            for record in self._fetch(mapping.endpoint.path, params, stats):
                self._sync_record(mapping, record, resolver, options, stats)

            if stats["errors"]:
                raise self.error_class("\n".join(stats["errors"]))
            try:
                with transaction.atomic():
                    resolver.resolve_deferred()
                    if mapping.post_sync is not None:
                        mapping.post_sync(stats)
            except ResolutionError as e:
                error = format_msg("DEFERRED_LINK_FAILURE", entity=model_name, error=str(e))
                stats["errors"].append(error)
                logger.error(error)  # noqa: TRY400
                raise self.error_class(error) from e
            self.store.register_sync(model, at=started)
            logger.info(format_msg("SYNC_COMPLETE", entity=model_name, result=stats, errors_count=0))
        return stats

    def _sync_record(
        self, mapping: SyncMapping[Any], record: Record, resolver: Resolver, options: Options, stats: Stats
    ) -> None:
        if mapping.should_process is not None and not mapping.should_process(record, options):
            return
        if not (reference := record.get(mapping.remote_id)):
            # the record itself is not logged: it may hold personal data
            error = format_msg("RECORD_MISSING_REFERENCE_ID", remote_id=mapping.remote_id)
            stats["errors"].append(error)
            logger.error(error)
            return
        try:
            with transaction.atomic():
                defaults = resolver.resolve_values(record)
                deferred = resolver.deferred_values(record)
                if mapping.prepare is not None:
                    defaults = mapping.prepare(record, defaults)
                instance, created = mapping.model._default_manager.update_or_create(
                    defaults=defaults, **{mapping.reference_id: reference}
                )
                resolver.set_many_to_many(instance, record)
                if mapping.m2m_hook is not None:
                    mapping.m2m_hook(instance, record)
                if mapping.post_process is not None:
                    mapping.post_process(instance, created)
        except SkipRecordError as e:
            stats["skip"] += 1
            logger.warning(format_msg("RECORD_SKIPPED", reference_id_val=reference, error=str(e)))
        except self.record_errors as e:
            error = format_msg("RECORD_SYNC_FAILURE", reference_id_val=reference, error=str(e))
            stats["errors"].append(error)
            logger.error(error)  # noqa: TRY400
        else:
            stats["add" if created else "upd"] += 1
            resolver.defer(reference, deferred)

    def run_many(
        self,
        mappings: Iterable[SyncMapping[Any]],
        *,
        delta: bool = False,
        options: Options | None = None,
    ) -> dict[str, Stats]:
        """Sync several mappings in the given order (see :meth:`Registry.ordered`). Stops at the first failure."""
        return {mapping.name: self.run(mapping, delta=delta, options=options) for mapping in mappings}
