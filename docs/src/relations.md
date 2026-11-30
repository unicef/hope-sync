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
| `on_missing` | `"skip"` | Empty value or no matching row: `"skip"` the record, set `"null"`, or count an `"error"`. |
| `required` | `False` | Absent key fails the record. |
| `case_insensitive` | `False` | Match with `__iexact`. |
| `deferred` | `False` | Set after all records are saved. See below. |

A skipped record is logged as a warning and not counted. Skip is the default so that a child whose parent
has not been synced yet is not created half-linked; it is picked up on a later run.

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

"parent": ForeignKey(SELF, source="parent", lookup="hope_id", deferred=True,
                     deferred_errors=(InvalidMove,))
```

Deferred links are collected while records are saved and applied at the end of the run in one
`bulk_update` per field, so records can come in any order.

- A record without a parent value keeps its current parent.
- A missing child or parent row is logged at INFO and skipped; with `on_missing="null"` the link is cleared.
  `on_missing="error"` is not allowed for deferred links.
- Exceptions listed in `deferred_errors` from the bulk update are logged instead of raised.

Rebuild derived data, such as MPTT tree fields, in `post_sync`:

```python
post_sync=lambda stats: Area.objects.rebuild()
```

## Ordering between mappings

A mapping whose foreign keys point at another synced model should list it in `depends_on`.
`Registry.ordered()` returns mappings with dependencies first. See [Engine](engine.md#ordering).
