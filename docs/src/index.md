# HOPE Sync

HOPE Sync copies records from a remote system into local Django models.

Each entity is described once by a [`SyncMapping`](mappings.md): the endpoint to read, the local model to fill,
how remote fields map to local ones, and how related rows are found. A [`SyncEngine`](engine.md) runs mappings:
it fetches the records, upserts them, resolves [relations](relations.md), and reports what changed.

The library never names a concrete model or field. HOPE core programmes, Aurora registrations or any other
REST resource are just different mappings.

```mermaid
flowchart LR
    C[Client.get] -->|records| E[SyncEngine]
    M[SyncMapping] --> E
    E --> R[Resolver]
    R -->|FK / M:N lookups| DB[(Django models)]
    E -->|update_or_create| DB
    S[SyncStore] <-->|last sync date| E
```

## What a run does

For one mapping, `SyncEngine.run()`:

1. Takes a lock named `<lock_prefix>:<model_name>`, so the same model is never synced twice at once, and notes
   the start time of the run.
2. Builds the query parameters. With `delta=True` it adds the endpoint's `delta_param` set to the last successful
   sync date from the store. This happens under the lock, so a run that waited reads the checkpoint the previous
   run just wrote.
3. For each record from the client:
    - skips it silently if `should_process` returns false, and fails it if it has no remote id;
    - in one transaction: builds the field values, resolves the foreign keys (a reference that cannot be
      resolved fails the record, see [Relations](relations.md)) and reads the deferred references, calls `prepare`, runs `update_or_create` on
      `reference_id`, sets many-to-many fields, calls `m2m_hook` and `post_process`;
    - counts it as added, updated or skipped, or records the error.
4. If any record failed, raises `SyncError` with all messages. The sync is not registered, so the next delta
   sync fetches those records again.
5. Otherwise, in one transaction, sets the deferred links (e.g. tree parents) and calls `post_sync`; if a link cannot
   be resolved, both are rolled back and the run fails as in step 4. Then registers the sync in the store with the start time from step 1. A remote change made while the run was in progress is newer than that time,
   so the next delta sync fetches it.

## Next

- [Mappings](mappings.md): describing fields.
- [Relations](relations.md): foreign keys, many-to-many and deferred links.
- [Engine](engine.md): clients, stores, delta sync, errors and ordering.
- [API reference](api.md).
