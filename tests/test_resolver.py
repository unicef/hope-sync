import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from demo import mappings
from demo.models import Branch, Category, Nation, Node, Project

from hope_sync import Endpoint, ForeignKey, ManyToMany, ResolutionError, SyncMapping
from hope_sync.resolver import Resolver

pytestmark = pytest.mark.django_db


@pytest.fixture
def branch():
    return Branch.objects.create(remote_ref="b1", title="B", short_code="AF01")


def fk(**kwargs):
    return ForeignKey(**{"source": "code", "lookup": "short_code", **kwargs})


def resolver_for(**fields):
    mapping = SyncMapping(name="t", model=Project, endpoint=Endpoint("t"), reference_id="remote_ref", fields=fields)
    return Resolver(mapping)


def test_fk_found(branch):
    assert resolver_for().resolve_fk("branch", fk(), {"code": "AF01"}) == branch


def test_fk_case_insensitive(branch):
    assert resolver_for().resolve_fk("branch", fk(case_insensitive=True), {"code": "af01"}) == branch


def test_fk_transform(branch):
    spec = fk(source="url", transform=lambda url: url.rstrip("/").rsplit("/", 1)[-1])
    assert resolver_for().resolve_fk("branch", spec, {"url": "https://x/api/branch/AF01/"}) == branch


def test_fk_unknown_value_errors(branch):
    with pytest.raises(ResolutionError, match=r"branch: Branch not found \(short_code='NOPE'\)"):
        resolver_for().resolve_fk("branch", fk(), {"code": "NOPE"})


@pytest.mark.parametrize("record", [{"code": None}, {"code": ""}, {}])
def test_fk_empty_value_of_not_nullable_field_errors(branch, record):
    with pytest.raises(ResolutionError, match="branch: empty reference, but the field is not nullable"):
        resolver_for().resolve_fk("branch", fk(), record)


@pytest.mark.parametrize("record", [{"category": None}, {"category": ""}, {}])
def test_fk_empty_value_of_nullable_field_is_none(record):
    spec = ForeignKey(source="category", lookup="remote_ref")
    assert resolver_for().resolve_fk("category", spec, record) is None


def test_fk_unknown_value_of_nullable_field_errors():
    spec = ForeignKey(source="category", lookup="remote_ref")
    with pytest.raises(ResolutionError, match="Category not found"):
        resolver_for().resolve_fk("category", spec, {"category": "gone"})


def test_fk_value_the_lookup_cannot_hold_errors():
    spec = ForeignKey(source="category", lookup="pk")
    with pytest.raises(ResolutionError, match="Category not found"):
        resolver_for().resolve_fk("category", spec, {"category": "not-a-number"})


def test_fk_ambiguous_value_errors():
    Branch.objects.create(remote_ref="b1", title="B", short_code="AF01")
    Branch.objects.create(remote_ref="b2", title="b", short_code="af01")
    with pytest.raises(ResolutionError, match=r"branch: several Branch rows match \(short_code='Af01'\)"):
        resolver_for().resolve_fk("branch", fk(case_insensitive=True), {"code": "Af01"})


def test_value_the_field_cannot_hold_never_matches_a_null_entry(branch):
    # "abc" cannot be an id: it must not match a row whose lookup value is NULL
    assert resolver_for()._find("branch", "id", {None: branch}, "abc", case_insensitive=False) is None


def test_fk_required_key():
    with pytest.raises(KeyError):
        resolver_for().resolve_fk("branch", fk(required=True), {})


def test_transform_returning_none_is_empty(branch):
    with pytest.raises(ResolutionError, match="empty reference"):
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
        record = {"countries": [{"iso_code2": "af"}, {"iso_code2": "UA"}, {"iso_code2": None}]}
        resolver.set_many_to_many(branch, record)
        assert set(branch.nations.all()) == set(nations)

    @pytest.mark.parametrize(
        ("value", "error"),
        [
            ([{"iso_code2": "AF"}, {"iso_code2": "ZZ"}], "nations: Nation not found (alpha2 in ['ZZ'])"),
            ([{"iso_code2": "AF"}, "bad"], "nations: expected an object with 'iso_code2', got 'bad'"),
            ([{"iso_code2": "AF"}, {"iso_code": "UA"}], "nations: expected an object with 'iso_code2', got {'iso"),
            ({}, "nations: expected a list, got dict"),
            ("AF", "nations: expected a list, got str"),
        ],
        ids=["unknown", "not-a-dict", "renamed-key", "empty-dict", "string"],
    )
    def test_unexpected_value_errors_and_leaves_relation(self, branch, nations, resolver, value, error):
        branch.nations.set(nations[1:])
        with pytest.raises(ResolutionError, match=re.escape(error)):
            resolver.set_many_to_many(branch, {"countries": value})
        assert list(branch.nations.all()) == nations[1:]

    def test_ambiguous_value_errors(self, branch):
        Nation.objects.create(remote_ref="n1", name="A", alpha2="AF")
        Nation.objects.create(remote_ref="n2", name="a", alpha2="af")
        with pytest.raises(ResolutionError, match=r"nations: several Nation rows match \(alpha2='Af'\)"):
            Resolver(mappings.branches()).set_many_to_many(branch, {"countries": [{"iso_code2": "Af"}]})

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
                fields={"nations": ManyToMany(source="codes", lookup="alpha2", transform=str.upper)},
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
        resolver.defer("child", resolver.deferred_values({"parent": "root"}))
        resolver.defer("root", resolver.deferred_values({"parent": None}))
        resolver.resolve_deferred()
        child.refresh_from_db()
        parent.refresh_from_db()
        assert child.parent == parent
        assert parent.parent is None

    def test_missing_child_or_parent_errors_after_saving_the_rest(self):
        root = Node.objects.create(remote_ref="root", name="r")
        Node.objects.create(remote_ref="child", name="c")
        Node.objects.create(remote_ref="other", name="o")
        resolver = Resolver(mappings.nodes())
        resolver.defer("ghost", resolver.deferred_values({"parent": "root"}))
        resolver.defer("child", resolver.deferred_values({"parent": "ghost-parent"}))
        resolver.defer("other", resolver.deferred_values({"parent": "root"}))
        with pytest.raises(ResolutionError) as e:
            resolver.resolve_deferred()
        assert "Node 'ghost' not found to set 'parent'" in str(e.value)
        assert "'child': parent: Node not found (remote_ref='ghost-parent')" in str(e.value)
        assert Node.objects.get(remote_ref="child").parent is None
        assert Node.objects.get(remote_ref="other").parent == root

    @pytest.mark.parametrize("record", [{"parent": None}, {"parent": ""}, {}])
    def test_empty_parent_clears_link(self, record):
        root = Node.objects.create(remote_ref="root", name="r")
        child = Node.objects.create(remote_ref="child", name="c", parent=root)
        resolver = Resolver(mappings.nodes())
        resolver.defer("child", resolver.deferred_values(record))
        resolver.resolve_deferred()
        child.refresh_from_db()
        assert child.parent is None

    def test_empty_reference_of_not_nullable_field_errors(self, branch):
        Project.objects.create(remote_ref="p1", title="P", status="x", branch=branch)
        resolver = resolver_for(branch=fk(deferred=True))
        resolver.defer("p1", resolver.deferred_values({"code": None}))
        with pytest.raises(ResolutionError, match="'p1': branch: empty reference"):
            resolver.resolve_deferred()

    def test_case_insensitive_and_typed_values(self):
        branch = Branch.objects.create(remote_ref="7", title="B", short_code="AF01")
        project = Project.objects.create(remote_ref="1", title="P", status="x", branch=branch)
        resolver = resolver_for(branch=fk(deferred=True, case_insensitive=True))
        resolver.defer(1, resolver.deferred_values({"code": "af01"}))
        resolver.resolve_deferred()
        project.refresh_from_db()
        assert project.branch == branch

    def test_ambiguous_parent_errors(self):
        Node.objects.create(remote_ref="ROOT", name="r1")
        Node.objects.create(remote_ref="root", name="r2")
        Node.objects.create(remote_ref="child", name="c")
        spec = ForeignKey(source="parent", lookup="remote_ref", deferred=True, case_insensitive=True)
        resolver = Resolver(mappings.nodes(fields={"name": "name", "parent": spec}))
        resolver.defer("child", resolver.deferred_values({"parent": "Root"}))
        with pytest.raises(ResolutionError, match=r"'child': parent: several Node rows match \(remote_ref='Root'\)"):
            resolver.resolve_deferred()

    def test_queries_do_not_grow_with_records(self):
        def count(n):
            Node.objects.all().delete()
            Node.objects.bulk_create(Node(remote_ref=f"n{i}", name="n") for i in range(n + 1))
            resolver = Resolver(mappings.nodes())
            for i in range(1, n + 1):
                resolver.defer(f"n{i}", resolver.deferred_values({"parent": f"n{i - 1}"}))
            with CaptureQueriesContext(connection) as ctx:
                resolver.resolve_deferred()
            return len(ctx.captured_queries)

        assert count(2) == count(20)

    def test_nothing_deferred_runs_no_queries(self, django_assert_num_queries):
        with django_assert_num_queries(0):
            Resolver(mappings.nodes()).resolve_deferred()

    @pytest.mark.parametrize("lookup", ["id", "pk"])
    def test_value_the_lookup_cannot_hold_errors(self, branch, lookup):
        Project.objects.create(remote_ref="p1", title="P", status="x", branch=branch)
        resolver = resolver_for(branch=fk(lookup=lookup, deferred=True))
        resolver.defer("p1", resolver.deferred_values({"code": "not-a-number"}))
        with pytest.raises(ResolutionError, match=rf"'p1': branch: Branch not found \({lookup}='not-a-number'\)"):
            resolver.resolve_deferred()
