# Mappings

A `SyncMapping` says how one remote endpoint fills one local model.

```python
from hope_sync import Endpoint, Field, SyncMapping, copy_fields

countries = SyncMapping(
    name="countries",
    model=Country,
    endpoint=Endpoint("lookups/country", params={"format": "json"}, delta_param="updated_at_after"),
    reference_id="hope_id",
    fields=copy_fields("name", "iso_code2", "iso_code3"),
)
```

| Attribute | Meaning |
|---|---|
| `name` | Unique name, used by the `Registry` and `depends_on`. |
| `model` | Local model to upsert. |
| `endpoint` | Path, fixed query parameters, and the delta-sync parameter. |
| `reference_id` | Local field that stores the remote id. Rows are matched on it. |
| `remote_id` | Remote key holding the id. Default `"id"`. Records without it are skipped. |
| `fields` | Local field name → spec. |
| `depends_on` | Mappings that must run first. |
| hooks | `should_process`, `prepare`, `m2m_hook`, `post_process`, `post_sync`. See below. |

## Fields

Each entry in `fields` maps a **local** field name to a spec:

```python
fields={
    "name": Field(),                          # same name on both sides
    "label": "title",                         # shorthand for Field("title")
    "start_date": Field(required=True),       # absent key fails the record
    "area_level": Field(default=1),           # used when the key is absent
    "budget": Field("amount", transform=int), # transform applied to non-None values
    "iso2": Field("country.iso_code2"),       # dotted path into nested dicts
}
```

- `default` is used only when the key is absent, not when its value is `None`, like `dict.get`.
  Mutable defaults (`{}`, `[]`) are copied for every record.
- `transform` is not called for `None`.
- `copy_fields("a", "b")` is `{"a": Field(), "b": Field()}`.

Related rows use `ForeignKey` and `ManyToMany`; see [Relations](relations.md).

## Endpoint

```python
Endpoint(
    "programs",
    params={"format": "json"},          # sent on every request
    delta_param="updated_at_after",     # None: the endpoint has no delta filter, every run is a full fetch
    delta_format=lambda dt: dt.date().isoformat(),  # the default
)
```

## Hooks

| Hook | Signature | Called |
|---|---|---|
| `should_process` | `(record, options) -> bool` | Before anything else. False skips the record silently. `options` is what was passed to `run()`. |
| `prepare` | `(record, defaults) -> defaults` | In the record's transaction, after fields and foreign keys are resolved and just before `update_or_create`. Returns the values to save. Use it for checks that need the current row, e.g. with `select_for_update`. Raising fails (or, with `SkipRecordError`, skips) the record. |
| `m2m_hook` | `(instance, record)` | After the row and its `ManyToMany` fields are saved, in the same transaction. |
| `post_process` | `(instance, created)` | Last, in the same transaction. Raise `SkipRecordError` to roll back and skip the record. |
| `post_sync` | `(stats)` | Once, after a successful run and after deferred links are set. |

Use hooks for business rules that do not belong in a mapping, e.g. assigning defaults to a newly created row
or rebuilding an MPTT tree.

## Validation

`mapping.validate()` checks that the reference field, every mapped field and every relation lookup exist.
The engine calls it at the start of every run, so a typo fails at once instead of on the first record.
