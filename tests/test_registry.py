from dataclasses import replace

import pytest
from demo import mappings

from hope_sync import Registry


@pytest.fixture
def registry():
    # registered children first on purpose
    return Registry([mappings.projects(), mappings.branches(), mappings.categories(), mappings.nations()])


def names(result):
    return [m.name for m in result]


def test_ordered_all(registry):
    assert names(registry.ordered()) == ["categories", "nations", "branches", "projects"]


def test_ordered_selection_ignores_outside_dependencies(registry):
    assert names(registry.ordered(["projects", "branches"])) == ["branches", "projects"]


def test_ordered_with_dependencies(registry):
    assert names(registry.ordered(["branches"], with_dependencies=True)) == ["nations", "branches"]


def test_lookup_and_len(registry):
    assert "nations" in registry
    assert registry["nations"].name == "nations"
    assert len(registry) == 4
    assert len(list(registry)) == 4


def test_unknown_name(registry):
    with pytest.raises(KeyError):
        registry.ordered(["nope"])


def test_unknown_dependency():
    registry = Registry([mappings.branches()])
    with pytest.raises(KeyError, match="unknown mapping 'nations'"):
        registry.ordered()


def test_duplicate():
    registry = Registry([mappings.nations()])
    with pytest.raises(ValueError, match="already registered"):
        registry.register(mappings.nations())


def test_cycle():
    registry = Registry(
        [replace(mappings.nations(), depends_on=("branches",)), mappings.branches()],
    )
    with pytest.raises(ValueError, match="Circular dependency"):
        registry.ordered()
