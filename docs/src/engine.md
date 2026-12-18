# Engine

```python
from hope_sync import SyncEngine

engine = SyncEngine(
    client,                       # required
    store,                        # optional; without it delta sync fetches everything
    source="HOPE core",           # used in log messages
    remote_errors=(RemoteError,), # client exceptions that abort the run with error_class
    error_class=HopeSyncError,    # SyncError or a subclass
)
stats = engine.run(programs, delta=True, options={"office": office})
```

## Client

Any object with this method:

```python
def get(self, path: str, params: dict[str, Any] | None = None) -> Iterable[dict[str, Any]]: ...
```

It must yield every record of `path` and follow pagination itself.

## Store and delta sync

A `SyncStore` remembers when each model was last synced successfully:

```python
class SyncStore(Protocol):
    def last_sync(self, model: type[Model]) -> datetime | None: ...
    def register_sync(self, model: type[Model], at: datetime) -> None: ...
```

With `run(..., delta=True)`, if the endpoint has a `delta_param` and the store has a date, the request gets
`{delta_param: delta_format(last_sync)}`. A run is registered only when it finished with no errors.

`at` is the time the run started, taken under the lock before the first request, not the time it finished.
Records changed on the remote while the run was in progress are therefore fetched again by the next delta sync.
The parameters are built under the lock too, so a run that waited for the lock uses the checkpoint the previous
run wrote.

The library ships `NullStore` (the default; remembers nothing) and `InMemoryStore` (for tests). Applications
implement their own on top of their bookkeeping table.

The library keeps one checkpoint per model. If the application syncs subsets of a model on their own, e.g. the
programmes of one office at a time with `should_process` and an option, its store must keep a **separate checkpoint
for each subset** (and the subset must be part of the delta request). Otherwise syncing office A advances the shared
checkpoint past changes made in office B, and the next delta sync of office B misses them.

## Errors

| Situation | Result |
|---|---|
| Client raises one of `remote_errors` | Error added to `stats["errors"]`, run aborted with `error_class`. |
| Client raises anything else | Propagates unchanged. |
| `SkipRecordError` while building or saving a record | Warning logged, counted in `stats["skip"]`. |
| One of `record_errors` while building or saving a record | Transaction rolled back, error collected, next record processed. |
| `SyncError` (e.g. `error_class`) raised by a hook | Same as `record_errors`: only that record fails. |
| Any collected error at the end | `error_class` raised with all messages; deferred links, `post_sync` and registration skipped. |
| Record without a remote id | Error collected (the record itself is not logged), next record processed. |
| A deferred link cannot be resolved | All deferred links and `post_sync` rolled back, error added to `stats["errors"]`, `error_class` raised; registration skipped. |

`record_errors` defaults to `DEFAULT_RECORD_ERRORS`: `DatabaseError`, `KeyError`, `AttributeError`, `ValueError`,
`TypeError` and `ResolutionError`.

## Stats

```python
{"errors": [], "add": 2, "upd": 5, "skip": 1}
```

`skip` counts records skipped with `SkipRecordError`. Records
rejected by `should_process` or without a remote id are not counted. Pass `stats=` to `run()` to accumulate into an
existing dict.

## Locking

The engine holds `lock(f"{lock_prefix}:{model_name}")` for the whole run, so two runs of the same model never
overlap. The default, `cache_lock`, uses `django.core.cache.cache.lock`, which django-redis and python-redis-lock
provide. If the default cache backend has no `lock()` (Django's LocMem, Memcached or `RedisCache`), it raises
`ImproperlyConfigured` instead of running unlocked.

Pass any `Callable[[str], ContextManager]` as `lock` to use something else, or `no_lock` to run without a lock on
purpose, e.g. in tests:

```python
from hope_sync import SyncEngine, no_lock

engine = SyncEngine(client, store, lock=no_lock)
```

## Ordering

```python
from hope_sync import Registry

registry = Registry([offices, beneficiary_groups, programs])
registry.ordered()                                           # all, dependencies first
registry.ordered(["programs"], with_dependencies=True)       # programs and what it depends on
engine.run_many(registry.ordered(["offices", "programs"]))   # stops at the first failing mapping
```

Mappings with no dependency between them keep registration order. A cycle raises `ValueError`.

## Logging

Messages go to the `hope_sync.engine` and `hope_sync.resolver` loggers. `log_to(stream)` temporarily sends the
`hope_sync` logger's output to a stream, e.g. a management command's `stdout`, and stops passing it to the parent
loggers meanwhile; the rest of the application's logging is untouched:

```python
with log_to(self.stdout):
    engine.run_many(registry.ordered())
```

Pass another logger name to capture more, e.g. `log_to(self.stdout, "root")` for everything.
