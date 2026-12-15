class SyncError(Exception):
    """A sync run failed: the remote API errored, or at least one record could not be saved."""


class SkipRecordError(Exception):
    """Raised while processing a record to skip it. The skip is logged, not counted as an error."""


class ResolutionError(Exception):
    """A reference could not be resolved: no row matches it, or it is empty and the field is not nullable."""
