import io
import logging

import pytest
from demo.models import Nation
from django.utils import timezone

from hope_sync import InMemoryStore, NullStore, format_msg, log_to
from hope_sync.protocols import Client, SyncStore


def test_format_msg():
    assert format_msg("RECORD_SKIPPED", reference_id_val="1", error="e") == "Skipped record '1': e"


def test_format_msg_unknown_key():
    with pytest.raises(KeyError):
        format_msg("NOPE")


def test_format_msg_missing_placeholder():
    with pytest.raises(ValueError, match="missing placeholder"):
        format_msg("RECORD_SKIPPED", error="e")


def test_log_to_redirects_and_restores():
    logger = logging.getLogger("hope_sync.test")
    original = list(logger.handlers)
    out = io.StringIO()
    with log_to(out, "hope_sync.test"):
        logger.info("hello")
    logger.info("after")
    assert out.getvalue() == "INFO hello\n"
    assert logger.handlers == original


def test_log_to_defaults_to_the_library_logger():
    root = logging.getLogger()
    library = logging.getLogger("hope_sync")
    root_handlers, propagate = list(root.handlers), library.propagate
    out = io.StringIO()
    with log_to(out):
        assert root.handlers == root_handlers  # the application's logging is untouched
        assert library.propagate is False
        logging.getLogger("hope_sync.engine").info("library")
        logging.getLogger("other").warning("other")
    assert out.getvalue() == "INFO library\n"
    assert library.propagate is propagate


def test_stores():
    assert NullStore().last_sync(Nation) is None
    at = timezone.now()
    NullStore().register_sync(Nation, at=at)
    store = InMemoryStore()
    assert store.last_sync(Nation) is None
    store.register_sync(Nation, at=at)
    assert store.last_sync(Nation) == at
    assert isinstance(store, SyncStore)


def test_fake_client_satisfies_protocol():
    from demo.clients import FakeClient

    assert isinstance(FakeClient(), Client)
