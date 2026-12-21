# HOPE Sync

[![Test](https://github.com/unicef/hope-sync/actions/workflows/test.yml/badge.svg)](https://github.com/unicef/hope-sync/actions/workflows/test.yml)
[![Lint](https://github.com/unicef/hope-sync/actions/workflows/lint.yml/badge.svg)](https://github.com/unicef/hope-sync/actions/workflows/lint.yml)
[![Documentation](https://github.com/unicef/hope-sync/actions/workflows/docs.yml/badge.svg)](https://unicef.github.io/hope-sync/)
[![Pypi](https://badge.fury.io/py/hope-sync.svg)](https://badge.fury.io/py/hope-sync)

Sync records from a remote system (HOPE core, Aurora, or any REST API) into local Django models.

You describe each entity once, declaratively: which endpoint, which local model, which fields map to which,
and how foreign keys are found. The engine does the rest: fetching, delta sync, locking, upserts,
foreign-key and many-to-many resolution, error collection and stats.

The library knows nothing about the models it fills. Every model and field name comes from your mappings.

## Install

```bash
pip install hope-sync
```

Requires Python 3.13+ and Django 5.2 or 6.x (tested on 5.2, 6.0 and 6.1). Adding `hope_sync` to `INSTALLED_APPS` is not needed.

## Quick example

```python
from hope_sync import Endpoint, Field, ForeignKey, Registry, SyncEngine, SyncMapping, copy_fields

registry = Registry()

registry.register(SyncMapping(
    name="offices",
    model=Office,
    endpoint=Endpoint("business-areas", params={"format": "json"}, delta_param="updated_at_after"),
    reference_id="hope_id",                 # local field holding the remote "id"
    fields=copy_fields("name", "code"),
))

registry.register(SyncMapping(
    name="programs",
    model=Program,
    endpoint=Endpoint("programs", params={"format": "json"}, delta_param="updated_at_after"),
    reference_id="hope_id",
    depends_on=("offices",),
    fields={
        **copy_fields("name", "status"),
        "start_date": Field(required=True),
        # remote "business_area_code" matched against Office.code; a record with no match fails the run
        "country_office": ForeignKey(source="business_area_code", lookup="code"),
    },
    should_process=lambda record, options: record["status"] in ("ACTIVE", "DRAFT"),
))

engine = SyncEngine(MyClient(), store=MySyncStore(), remote_errors=(MyApiError,))
stats = engine.run_many(registry.ordered(), delta=True)
# {"offices": {"errors": [], "add": 3, "upd": 10, "skip": 0}, "programs": {...}}
```

`MyClient` is any object with `get(path, params) -> Iterable[dict]` that follows pagination itself.
`MySyncStore` remembers when each model was last synced. Runs of the same model are locked through the cache, so
the default cache backend needs `lock()` (django-redis, python-redis-lock); otherwise pass `lock=`. See the
[documentation](https://unicef.github.io/hope-sync/).

## Development

```bash
uv sync
uv run pytest
uv run tox -e lint
uv run tox -e mypy
uv run tox -e docs
```

Tests use SQLite and the demo app in `tests/_demoapp`; no database server is needed.

## License

MIT
