# Relations

## Foreign keys

```python
"country_office": ForeignKey(source="business_area_code", lookup="code")
```

`country_office` is a foreign key to `Office` on the local model, so the value of `record["business_area_code"]` is
looked up as `Office.objects.get(code=value)`. The related model is always read from the local field
(`_meta.get_field(name).related_model`), so a mapping never names it, and a relation to the model itself (a tree
parent) needs nothing special. `SyncMapping.validate()` checks that a `ForeignKey` maps a local foreign key (or
one-to-one) field, a `ManyToMany` a many-to-many relation (forward, or reverse through `related_name`), and that `lookup` exists on the related model.

| Option | Default | Meaning |
|---|---|---|
| `source` | | Remote key or dotted path. |
| `lookup` | | Field of the related model the value is matched against. |
| `transform` | `None` | Applied to the remote value first. Returning `None` means "empty". |
| `required` | `False` | Absent key fails the record. |
| `case_insensitive` | `False` | Match string values ignoring case. |
| `deferred` | `False` | Set after all records are saved. See below. |

### When a reference cannot be resolved

The same rules apply to regular and deferred foreign keys:

- **A non-empty value that matches no row, or several rows** (e.g. `AF` and `af` with `case_insensitive`), raises
  `ResolutionError`. A value the lookup field cannot hold (e.g. `"abc"` for an integer) matches no row. The record fails (a deferred link fails the
  run), the run raises at the end and is not registered, so the next delta sync fetches the records again.
- **An empty value** (key absent, `None`, `""`, or `transform` returning `None`) sets the key to `None` if the local
  field is nullable (`null=True`), and raises `ResolutionError` otherwise.

There is no option to skip a record because a related row is missing: with delta sync a skipped record would not be
fetched again. To leave records out on purpose, filter them with `should_process`, or raise `SkipRecordError` from a
hook (counted in `stats["skip"]`):

```python
def should_process_program(record, options):
    # programmes of offices we do not sync are left out on purpose
    return Office.objects.filter(code=record["business_area_code"]).exists()
```

Extracting an id from a URL:

```python
def last_segment(url: str) -> int | None:
    try:
        return int(url.rstrip("/").rsplit("/", 1)[-1])
    except ValueError:
        return None

"project": ForeignKey(source="project", lookup="reference_pk", transform=last_segment, required=True)
```

## Many-to-many

```python
"countries": ManyToMany(source="countries", item_key="iso_code2", lookup="iso_code2",
                        case_insensitive=True)
```

With `record["countries"] == [{"iso_code2": "af"}, {"iso_code2": "UA"}]`, the office's countries are set to the
rows whose `iso_code2` is `AF` or `UA`.

- The relation can also be the reverse of a many-to-many field declared on the other model, under its
  `related_name` (e.g. `"branches"` on `Nation` for `Branch.nations = ManyToManyField(Nation, related_name="branches")`).
- Key absent from the record: the relation is left as it is.
- `[]` or `None`: the relation is cleared. Anything else that is not a list (e.g. `{}`) raises `ResolutionError`, so
  an unexpected API response never removes existing links.
- `None` values are ignored.
- A value that matches no row or several rows, or an item that is not a dict with `item_key` when `item_key` is set
  (e.g. the remote renamed the key), raises `ResolutionError`: the record is rolled back and counted as failed, so
  a record never ends up with only part of its links.
- The related table is read once per run into an index. Rows created later in the same run are not seen.

## Deferred links and trees

A link to a row that may arrive later in the same response, typically a parent in a tree, must be deferred:

```python
"parent": ForeignKey(source="parent", lookup="hope_id", deferred=True)
```

The deferred values are read (and `transform`ed) inside each record's transaction, so a failing `transform` fails
that record. The links are applied at the end of the run, so records can come in any order. For each field the resolver reads all the records in one query and all the related rows in one query,
then saves the links with a batched `bulk_update`.

- `deferred=True` changes only *when* the link is set, not the rules above. An empty parent clears the link (or
  fails if the field is not nullable).
- Deferred links and `post_sync` run in one transaction. If a record or a non-empty parent is not found (or is
  ambiguous), all deferred links of the run are rolled back and `post_sync` does not run, so a tree is never left
  half-updated; the records themselves stay saved. The run fails with every problem listed and is not registered,
  so the next delta sync fetches the records again.

Rebuild derived data, such as MPTT tree fields, in `post_sync`:

```python
post_sync=lambda stats: Area.objects.rebuild()
```

## Ordering between mappings

A mapping whose foreign keys point at another synced model should list it in `depends_on`.
`Registry.ordered()` returns mappings with dependencies first. See [Engine](engine.md#ordering).
