import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final, Literal, Protocol

MESSAGES: Final[dict[str, str]] = {
    "DEFERRED_LINK_FAILURE": "Failed to set deferred links of '{entity}':\n{error}",
    "RECORD_MISSING_REFERENCE_ID": "Record without '{remote_id}' cannot be synced",
    "RECORD_SKIPPED": "Skipped record '{reference_id_val}': {error}",
    "RECORD_SYNC_FAILURE": "Failed to sync DB record '{reference_id_val}': {error}",
    "REMOTE_API_FAILURE": "API Error fetching '{path}': {error}",
    "SYNC_COMPLETE": "Sync complete for '{entity}' with result {result} with '{errors_count}' errors.",
    "SYNC_START": "Start fetching '{entity}' data from {source}...",
}


def format_msg(key: str, **kwargs: Any) -> str:
    """Render the message template ``key`` from :data:`MESSAGES`."""
    if (template := MESSAGES.get(key)) is None:
        raise KeyError(f"Log key '{key}' not found in MESSAGES configuration.")
    try:
        return template.format(**kwargs).rstrip("\n")
    except KeyError as e:
        raise ValueError(f"Log format error for key '{key}': missing placeholder {e}. Provided args: {kwargs}") from e


class Writable(Protocol):
    """Any text stream: a file, ``sys.stdout``, ``io.StringIO``, Django's ``OutputWrapper``..."""

    def write(self, s: str, /) -> object: ...


@contextmanager
def log_to(
    out: Writable,
    logger_name: str = "hope_sync",
    level: Literal[0, 10, 20, 30, 40, 50] = logging.INFO,
    log_format: str = "%(levelname)s %(message)s",
) -> Iterator[None]:
    """Temporarily send the logs of ``logger_name`` to ``out`` instead of its usual handlers.

    By default only this library's logger (``"hope_sync"``) is redirected, and its records are not passed on to the
    parent loggers meanwhile; the rest of the application's logging is untouched. Pass ``"root"`` to capture
    everything, e.g. in a management command.
    """
    logger = logging.getLogger(logger_name)
    handlers_backup = tuple(logger.handlers)
    level_backup = logger.level
    propagate_backup = logger.propagate

    for existing in handlers_backup:
        logger.removeHandler(existing)

    handler = logging.StreamHandler(out)
    handler.setFormatter(logging.Formatter(log_format))
    handler.setLevel(level)
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False

    try:
        yield None
    finally:
        logger.removeHandler(handler)
        for existing in handlers_backup:
            logger.addHandler(existing)
        logger.setLevel(level_backup)
        logger.propagate = propagate_backup
