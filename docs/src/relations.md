# Relations

## Foreign keys

```python
"country_office": ForeignKey(Office, source="business_area_code", lookup="code")
```

The value of `record["business_area_code"]` is looked up as `Office.objects.get(code=value)`.

| Option | Default | Meaning |
|---|---|---|
| `model` | | Related model: a class, `"app_label.Model"`, or `SELF`. |
| `source` | | Remote key or dotted path. |
| `lookup` | | Field of `model` the value is matched against. |
| `transform` | `None` | Applied to the remote value first. Returning `None` means "missing". |
| `on_missing` | `"error"` | Empty value or no matching row: count an `"error"`, `"skip"` the record, or set `"null"`. |
| `required` | `False` | Absent key fails the record. |
| `case_insensitive` | `False` | Match with `__iexact`. |
| `deferred` | `False` | Set after all records are saved. See below. |

### Choosing `on_missing`

- `"error"` (default): the record fails, the other records are still processed, and the run raises at the end
  without being registered. The next delta sync asks for the same records again, so nothing is lost once the
  related row exists. Use it when a missing row means the related entity has not been synced yet.
- `"skip"`: the record is logged as a warning and counted in `stats["skip"]`, and the run can still succeed.
  With delta sync **a skipped record is not fetched again** until it changes on the remote or a full sync runs.
  Use it only when the missing row is expected and permanent, e.g. records of an office you filter out on
  purpose.
- `"null"`: the record is saved with an empty link. For optional relations.

Extracting an id from a URL:

```python
def last_segment(url: str) -> int | None:
    try:
        return int(url.rstrip("/").rsplit("/", 1)[-1])
    except ValueError:
        return None

"project": ForeignKey(Project, source="project", lookup="reference_pk", transform=last_segment, required=True)
```

## Many-to-many

```python
"countries": ManyToMany(Country, source="countries", item_key="iso_code2", lookup="iso_code2",
                        case_insensitive=True)
```

With `record["countries"] == [{"iso_code2": "af"}, {"iso_code2": "UA"}]`, the office's countries are set to the
rows whose `iso_code2` is `AF` or `UA`.

- Key absent from the record: the relation is left as it is.
- Empty list or `None`: the relation is cleared.
- Values matching no row, and non-dict items when `item_key` is set, are ignored.
- The related table is read once per run into an index. Rows created later in the same run are not seen.

## Deferred links and trees

A link to a row that may arrive later in the same response, typically a parent in a tree, must be deferred:

```python
from hope_sync import SELF

"parent": ForeignKey(SELF, source="parent", lookup="hope_id", deferred=True, on_missing="skip",
                     deferred_errors=(InvalidMove,))
```

Deferred links are collected while records are saved and applied at the end of the run in one
`bulk_update` per field, so records can come in any order.

- A record without a parent value keeps its current parent.
- Deferred links must set `on_missing` explicitly: `"skip"` logs a missing child or parent row at INFO and
  leaves the link as it is; `"null"` clears it. `"error"` is not allowed, because the run's records are already
  saved when deferred links are set.
- Exceptions listed in `deferred_errors` from the bulk update are logged instead of raised.

Rebuild derived data, such as MPTT tree fields, in `post_sync`:

```python
post_sync=lambda stats: Area.objects.rebuild()
```

## Ordering between mappings

A mapping whose foreign keys point at another synced model should list it in `depends_on`.
`Registry.ordered()` returns mappings with dependencies first. See [Engine](engine.md#ordering).
