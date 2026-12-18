from collections.abc import Iterator
from typing import Any


class FakeRemoteError(Exception):
    pass


class FakeClient:
    """In-memory client. ``pages`` maps a path to a list of pages; each page is a list of records."""

    def __init__(self, pages: dict[str, list[list[dict[str, Any]]]] | None = None, fail_after: int | None = None):
        self.pages = pages or {}
        self.fail_after = fail_after
        self.calls: list[tuple[str, dict[str, Any]]] = []

    @classmethod
    def single(cls, path: str, *records: dict[str, Any]) -> "FakeClient":
        return cls({path: [list(records)]})

    def get(self, path: str, params: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        self.calls.append((path, dict(params or {})))
        for number, page in enumerate(self.pages.get(path, [])):
            if self.fail_after is not None and number >= self.fail_after:
                raise FakeRemoteError(f"page {number} failed")
            yield from page
