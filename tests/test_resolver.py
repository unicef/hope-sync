import logging

import pytest
from demo import mappings
from demo.models import Branch, Category, Nation, Node

from hope_sync import SELF, Endpoint, ForeignKey, ManyToMany, ResolutionError, SkipRecordError, SyncMapping
from hope_sync.resolver import Resolver

pytestmark = pytest.mark.django_db


@pytest.fixture
def branch():
    return Branch.objects.create(remote_ref="b1", title="B", short_code="AF01")


def fk(**kwargs):
    return ForeignKey(**{"model": Branch, "source": "code", "lookup": "short_code", **kwargs})


def resolver_for(**fields):
    return Resolver(SyncMapping(name="t", model=Node, endpoint=Endpoint("t"), reference_id="remote_ref", fields=fields))


def test_fk_found(branch):
    assert resolver_for().resolve_fk("branch", fk(), {"code": "AF01"}) == branch


def test_fk_case_insensitive(branch):
    assert resolver_for().resolve_fk("branch", fk(case_insensitive=True), {"code": "af01"}) == branch


def test_fk_transform(branch):
    spec = fk(source="url", transform=lambda url: url.rstrip("/").rsplit("/", 1)[-1])
    assert resolver_for().resolve_fk("branch", spec, {"url": "https://x/api/branch/AF01/"}) == branch


@pytest.mark.parametrize("record", [{"code": "NOPE"}, {"code": None}, {"code": ""}, {}])
def test_fk_missing_errors_by_default(branch, record):
    with pytest.raises(ResolutionError, match="Branch not found"):
        resolver_for().resolve_fk("branch", fk(), record)


def test_fk_missing_skip(branch):
    with pytest.raises(SkipRecordError, match="Branch not found"):
        resolver_for().resolve_fk("branch", fk(on_missing="skip"), {"code": "NOPE"})


def test_fk_missing_null(branch):
    assert resolver_for().resolve_fk("branch", fk(on_missing="null"), {"code": "NOPE"}) is None


def test_fk_missing_error(branch):
    with pytest.raises(ResolutionError):
        resolver_for().resolve_fk("branch", fk(on_missing="error"), {"code": "NOPE"})


def test_fk_required_key():
    with pytest.raises(KeyError):
        resolver_for().resolve_fk("branch", fk(required=True), {})


def test_transform_returning_none_is_missing(branch):
    with pytest.raises(ResolutionError):
        resolver_for().resolve_fk("branch", fk(transform=lambda v: None), {"code": "AF01"})


def test_resolve_values(branch):
    category = Category.objects.create(remote_ref="c1", label="C")
    resolver = Resolver(mappings.projects())
    record = {"name": "P", "status": "ACTIVE", "amount": "10", "branch_code": "AF01", "category": "c1"}
    assert resolver.resolve_values(record) == {
        "status": "ACTIVE",
        "title": "P",
        "budget": 10,
        "branch": branch,
        "category": category,
    }


class TestManyToMany:
    @pytest.fixture
    def nations(self):
        return [
            Nation.objects.create(remote_ref="n1", name="Afghanistan", alpha2="AF"),
            Nation.objects.create(remote_ref="n2", name="Ukraine", alpha2="UA"),
        ]

    @pytest.fixture
    def resolver(self):
        return Resolver(mappings.branches())

    def test_set(self, branch, nations, resolver):
        record = {"countries": [{"iso_code2": "af"}, {"iso_code2": "UA"}, {"iso_code2": "ZZ"}, {"x": 1}, "bad"]}
        resolver.set_many_to_many(branch, record)
        assert set(branch.nations.all()) == set(nations)

    def test_absent_key_leaves_relation(self, branch, nations, resolver):
        branch.nations.set(nations)
        resolver.set_many_to_many(branch, {})
        assert branch.nations.count() == 2

    @pytest.mark.parametrize("value", [[], None])
    def test_empty_clears(self, branch, nations, resolver, value):
        branch.nations.set(nations)
        resolver.set_many_to_many(branch, {"countries": value})
        assert branch.nations.count() == 0

    def test_plain_values_with_transform(self, branch, nations):
        resolver = Resolver(
            SyncMapping(
                name="b",
                model=Branch,
                endpoint=Endpoint("b"),
                reference_id="remote_ref",
                fields={"nations": ManyToMany(Nation, source="codes", lookup="alpha2", transform=str.upper)},
            )
        )
        resolver.set_many_to_many(branch, {"codes": ["af", None]})
        assert list(branch.nations.all()) == [nations[0]]

    def test_index_built_once_per_run(self, branch, nations, resolver, django_assert_num_queries):
        resolver.set_many_to_many(branch, {"countries": [{"iso_code2": "AF"}]})
        with django_assert_num_queries(3):  # no index query: read current, delete/insert diff
            resolver.set_many_to_many(branch, {"countries": [{"iso_code2": "UA"}]})


class TestDeferred:
    def test_parent_assigned_regardless_of_order(self):
        child = Node.objects.create(remote_ref="child", name="c")
        parent = Node.objects.create(remote_ref="root", name="r")
        resolver = Resolver(mappings.nodes())
        resolver.defer("child", {"parent": "root"})
        resolver.defer("root", {"parent": None})
        resolver.resolve_deferred()
        child.refresh_from_db()
        parent.refresh_from_db()
        assert child.parent == parent
        assert parent.parent is None

    def test_missing_child_or_parent_is_logged(self, caplog):
        Node.objects.create(remote_ref="child", name="c")
        resolver = Resolver(mappings.nodes())
        resolver.defer("ghost", {"parent": "child"})
        resolver.defer("child", {"parent": "ghost-parent"})
        with caplog.at_level(logging.INFO, logger="hope_sync.resolver"):
            resolver.resolve_deferred()
        assert "'ghost' not found" in caplog.text
        assert "'ghost-parent' not found" in caplog.text
        assert Node.objects.get(remote_ref="child").parent is None

    def test_missing_parent_null_clears_link(self):
        root = Node.objects.create(remote_ref="root", name="r")
        child = Node.objects.create(remote_ref="child", name="c", parent=root)
        spec = ForeignKey(SELF, source="parent", lookup="remote_ref", deferred=True, on_missing="null")
        resolver = resolver_for(parent=spec)
        resolver.defer("child", {"parent": "gone"})
        resolver.resolve_deferred()
        child.refresh_from_db()
        assert child.parent is None

    def test_bulk_update_errors_logged(self, caplog, monkeypatch):
        class BadMoveError(Exception):
            pass

        def boom(*args, **kwargs):
            raise BadMoveError("loop")

        Node.objects.create(remote_ref="a", name="a")
        spec = ForeignKey(
            SELF,
            source="parent",
            lookup="remote_ref",
            deferred=True,
            on_missing="skip",
            deferred_errors=(BadMoveError,),
        )
        resolver = resolver_for(parent=spec)
        resolver.defer("a", {"parent": "a"})
        monkeypatch.setattr(Node.objects, "bulk_update", boom)
        with caplog.at_level(logging.INFO, logger="hope_sync"):
            resolver.resolve_deferred()
        assert "Bulk update of 'node.parent' failed: loop" in caplog.text
