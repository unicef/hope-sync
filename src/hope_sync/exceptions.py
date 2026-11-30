class SyncError(Exception):
    """A sync run failed: the remote API errored, or at least one record could not be saved."""


class SkipRecordError(Exception):
    """Raised while processing a record to skip it. The skip is logged, not counted as an error."""


class ResolutionError(Exception):
    """A related object could not be resolved and its foreign key is configured with ``on_missing="error"``."""
