from collections.abc import Mapping
from typing import Any, TypedDict

type Record = dict[str, Any]
"""One record as returned by the remote API."""

type Options = Mapping[str, Any]
"""Run-time options passed to :meth:`SyncEngine.run` and forwarded to ``should_process``."""


class Stats(TypedDict):
    """Result of a run: collected errors and the number of rows added, updated and skipped.

    ``skip`` counts records skipped with :class:`SkipRecordError`, e.g. a foreign key with
    ``on_missing="skip"`` that found no row. Records rejected by ``should_process`` are not counted.
    """

    errors: list[str]
    add: int
    upd: int
    skip: int


def new_stats() -> Stats:
    return Stats(errors=[], add=0, upd=0, skip=0)
