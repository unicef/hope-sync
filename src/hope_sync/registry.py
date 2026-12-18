from collections.abc import Iterable, Iterator
from typing import Any

from .mapping import SyncMapping


class Registry:
    """Named collection of mappings that can be returned in dependency order."""

    def __init__(self, mappings: Iterable[SyncMapping[Any]] = ()) -> None:
        self._mappings: dict[str, SyncMapping[Any]] = {}
        for mapping in mappings:
            self.register(mapping)

    def register[M: SyncMapping[Any]](self, mapping: M) -> M:
        if mapping.name in self._mappings:
            raise ValueError(f"Mapping '{mapping.name}' is already registered")
        self._mappings[mapping.name] = mapping
        return mapping

    def __getitem__(self, name: str) -> SyncMapping[Any]:
        return self._mappings[name]

    def __contains__(self, name: object) -> bool:
        return name in self._mappings

    def __iter__(self) -> Iterator[SyncMapping[Any]]:
        return iter(self._mappings.values())

    def __len__(self) -> int:
        return len(self._mappings)

    def ordered(self, names: Iterable[str] | None = None, *, with_dependencies: bool = False) -> list[SyncMapping[Any]]:
        """Return mappings so that each comes after the mappings it depends on.

        Args:
            names: Mappings to return; all when ``None``.
            with_dependencies: Also include (transitively) the mappings that ``names`` depend on.
                Otherwise dependencies outside ``names`` are ignored.

        Ties keep registration order. Raises ``KeyError`` for an unknown name and ``ValueError`` on a cycle.

        """
        selected = list(self._mappings) if names is None else [self[name].name for name in names]
        if with_dependencies:
            selected = self._closure(selected)
        chosen = set(selected)
        order = [name for name in self._mappings if name in chosen]

        result: list[SyncMapping[Any]] = []
        done: set[str] = set()
        pending = order
        while pending:
            ready = [n for n in pending if all(d in done or d not in chosen for d in self._deps(n))]
            if not ready:
                raise ValueError(f"Circular dependency between mappings: {', '.join(pending)}")
            for name in ready:
                result.append(self._mappings[name])
                done.add(name)
            pending = [n for n in pending if n not in done]
        return result

    def _deps(self, name: str) -> tuple[str, ...]:
        deps = self._mappings[name].depends_on
        for dep in deps:
            if dep not in self._mappings:
                raise KeyError(f"Mapping '{name}' depends on unknown mapping '{dep}'")
        return deps

    def _closure(self, names: list[str]) -> list[str]:
        seen: set[str] = set()
        stack = list(names)
        while stack:
            if (name := stack.pop()) not in seen:
                seen.add(name)
                stack.extend(self._deps(name))
        return list(seen)
