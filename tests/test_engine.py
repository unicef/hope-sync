import logging
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from demo import mappings
from demo.clients import FakeClient, FakeRemoteError
from demo.models import Branch, Category, Nation, Node, Project

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from hope_sync import (
    Endpoint,
    ForeignKey,
    InMemoryStore,
    ManyToMany,
    SkipRecordError,
    SyncEngine,
    SyncError,
    cache_lock,
    new_stats,
    no_lock,
)

pytestmark = pytest.mark.django_db


class CustomSyncError(SyncError):
    pass


def engine(client, **kwargs):
    kwargs.setdefault("store", InMemoryStore())
    kwargs.setdefault("lock", no_lock)  # the test cache (LocMem) has no lock()
    return SyncEngine(client, remote_errors=(FakeRemoteError,), **kwargs)


def nation(ref, iso, name=None):
    return {"id": ref, "iso_code2": iso, "name": name or iso}


class TestUpsert:
    def test_create_then_update(self):
        client = FakeClient.single("nations", nation("n1", "AF"), nation("n2", "UA"))
        assert engine(client).run(mappings.nations()) == {"errors": [], "add": 2, "upd": 0, "skip": 0}

        client = FakeClient.single("nations", nation("n1", "AF", "Afghanistan"))
        assert engine(client).run(mappings.nations()) == {"errors": [], "add": 0, "upd": 1, "skip": 0}
        assert Nation.objects.get(remote_ref="n1").name == "Afghanistan"

    def test_all_pages_are_read(self):
        client = FakeClient({"nations": [[nation("n1", "AF")], [nation("n2", "UA")], [nation("n3", "UZ")]]})
        assert engine(client).run(mappings.nations())["add"] == 3

    def test_running_stats_are_reused(self):
        stats = {"errors": [], "add": 5, "upd": 1, "skip": 2}
        engine(FakeClient.single("nations", nation("n1", "AF"))).run(mappings.nations(), stats=stats)
        assert stats == {"errors": [], "add": 6, "upd": 1, "skip": 2}

    def test_running_stats_without_skip_key(self):
        stats = {"errors": [], "add": 0, "upd": 0}
        engine(FakeClient.single("nations", nation("n1", "AF"))).run(mappings.nations(), stats=stats)
        assert stats == {"errors": [], "add": 1, "upd": 0, "skip": 0}

    def test_record_without_id_fails_the_run(self, caplog):
        store = InMemoryStore()
        client = FakeClient.single("nations", {"iso_code2": "AF", "name": "secret"}, nation("n2", "UA"))
        with caplog.at_level(logging.INFO, logger="hope_sync"), pytest.raises(SyncError, match="without 'id'"):
            engine(client, store=store).run(mappings.nations())
        assert Nation.objects.filter(remote_ref="n2").exists()
        assert store.last_sync(Nation) is None
        assert "secret" not in caplog.text  # the record is not logged

    def test_record_rejected_by_should_process_needs_no_id(self):
        client = FakeClient.single("nations", {"iso_code2": "AF"}, nation("n2", "UA"))
        mapping = mappings.nations(should_process=lambda record, options: "id" in record)
        assert engine(client).run(mapping)["add"] == 1

    def test_custom_remote_id(self):
        client = FakeClient.single("nations", {"uuid": "u1", "iso_code2": "AF", "name": "A"})
        engine(client).run(mappings.nations(remote_id="uuid"))
        assert Nation.objects.filter(remote_ref="u1").exists()

    def test_should_process_receives_options(self):
        seen = []

        def only(record, options):
            seen.append(options)
            return record["iso_code2"] == options["iso"]

        client = FakeClient.single("nations", nation("n1", "AF"), nation("n2", "UA"))
        stats = engine(client).run(mappings.nations(should_process=only), options={"iso": "UA"})
        assert stats["add"] == 1
        assert list(Nation.objects.values_list("alpha2", flat=True)) == ["UA"]
        assert seen == [{"iso": "UA"}, {"iso": "UA"}]


class TestRelations:
    @pytest.fixture
    def branch(self):
        return Branch.objects.create(remote_ref="b1", title="B", short_code="AF01")

    def project(self, ref="p1", **extra):
        return {"id": ref, "name": "P", "status": "ACTIVE", "branch_code": "AF01", **extra}

    def test_foreign_keys(self, branch):
        Category.objects.create(remote_ref="c1", label="C")
        client = FakeClient.single("projects", self.project(category="c1", amount="7"), self.project("p2"))
        assert engine(client).run(mappings.projects())["add"] == 2
        p1, p2 = Project.objects.order_by("remote_ref")
        assert (p1.branch, p1.category.remote_ref, p1.budget) == (branch, "c1", 7)
        assert p2.category is None

    def test_missing_related_row_fails_by_default(self, branch):
        store = InMemoryStore()
        client = FakeClient.single("projects", self.project(branch_code="NOPE"), self.project("p2"))
        with pytest.raises(SyncError, match=r"Failed to sync DB record 'p1': branch: Branch not found"):
            engine(client, store=store).run(mappings.projects())
        assert Project.objects.filter(remote_ref="p2").exists()
        assert store.last_sync(Project) is None

    def test_empty_reference_of_not_nullable_field_fails(self, branch):
        client = FakeClient.single("projects", self.project(branch_code=None), self.project("p2"))
        with pytest.raises(SyncError, match=r"'p1': branch: empty reference, but the field is not nullable"):
            engine(client).run(mappings.projects())
        assert list(Project.objects.values_list("remote_ref", flat=True)) == ["p2"]

    def test_unresolved_many_to_many_fails_record(self):
        Nation.objects.create(remote_ref="n1", name="A", alpha2="AF")
        client = FakeClient.single(
            "branches",
            {"id": "b1", "name": "B", "code": "AF01", "countries": [{"iso_code2": "AF"}, {"iso_code2": "ZZ"}]},
        )
        with pytest.raises(SyncError, match=r"'b1': nations: Nation not found"):
            engine(client).run(mappings.branches())
        assert not Branch.objects.exists()

    def test_many_to_many(self):
        Nation.objects.create(remote_ref="n1", name="A", alpha2="AF")
        client = FakeClient.single(
            "branches",
            {"id": "b1", "name": "B", "code": "AF01", "countries": [{"iso_code2": "af"}]},
            {"id": "b2", "name": "X", "code": "X01", "active": False},
        )
        assert engine(client).run(mappings.branches())["add"] == 1
        assert list(Branch.objects.get().nations.values_list("alpha2", flat=True)) == ["AF"]

    def test_reverse_many_to_many(self):
        b1 = Branch.objects.create(remote_ref="b1", title="B1", short_code="AF01")
        Branch.objects.create(remote_ref="b2", title="B2", short_code="UA01")
        mapping = mappings.nations(
            fields={
                "name": "name",
                "alpha2": "iso_code2",
                "branches": ManyToMany(source="branches", lookup="short_code"),
            }
        )
        client = FakeClient.single("nations", {**nation("n1", "AF"), "branches": ["AF01"]})
        assert engine(client).run(mapping)["add"] == 1
        assert list(Nation.objects.get(remote_ref="n1").branches.all()) == [b1]

    def test_deferred_parents_children_first(self):
        client = FakeClient.single(
            "nodes",
            {"id": "leaf", "name": "leaf", "parent": "mid"},
            {"id": "mid", "name": "mid", "parent": "root"},
            {"id": "root", "name": "root", "extras": {"a": 1}},
        )
        assert engine(client).run(mappings.nodes())["add"] == 3
        leaf = Node.objects.get(remote_ref="leaf")
        assert leaf.parent.remote_ref == "mid"
        assert leaf.parent.parent.remote_ref == "root"
        assert leaf.extras == {}
        assert Node.objects.get(remote_ref="root").extras == {"a": 1}

    def test_update_without_parent_clears_parent(self):
        root = Node.objects.create(remote_ref="root", name="root")
        Node.objects.create(remote_ref="leaf", name="leaf", parent=root)
        engine(FakeClient.single("nodes", {"id": "leaf", "name": "renamed", "parent": None})).run(mappings.nodes())
        leaf = Node.objects.get(remote_ref="leaf")
        assert (leaf.name, leaf.parent) == ("renamed", None)

    def test_missing_deferred_parent_rolls_back_links_and_post_sync(self):
        store = InMemoryStore()
        calls = []
        client = FakeClient.single(
            "nodes",
            {"id": "root", "name": "root"},
            {"id": "leaf", "name": "leaf", "parent": "root"},
            {"id": "orphan", "name": "orphan", "parent": "gone"},
        )
        expected = r"Failed to set deferred links of 'node':\n'orphan': parent: Node not found"
        with pytest.raises(SyncError, match=expected):
            engine(client, store=store).run(mappings.nodes(post_sync=calls.append))
        assert Node.objects.count() == 3  # the records stay saved
        assert Node.objects.get(remote_ref="leaf").parent is None  # the resolvable link was rolled back
        assert calls == []
        assert store.last_sync(Node) is None

    def test_failing_deferred_transform_fails_the_record(self):
        def boom(value):
            raise ValueError("bad parent")

        parent = ForeignKey(source="parent", lookup="remote_ref", deferred=True, transform=boom)
        records = {"id": "root", "name": "root"}, {"id": "leaf", "name": "leaf", "parent": "x"}
        client = FakeClient.single("nodes", *records)
        fields = {"name": "name", "parent": parent}
        with pytest.raises(SyncError, match="'leaf': bad parent"):
            engine(client).run(mappings.nodes(fields=fields))
        assert list(Node.objects.values_list("remote_ref", flat=True)) == ["root"]


class TestHooks:
    def test_hook_order(self):
        Nation.objects.create(remote_ref="n1", name="A", alpha2="AF")
        calls = []
        mapping = mappings.branches(
            m2m_hook=lambda instance, record: calls.append(("m2m", instance.nations.count(), record["id"])),
            post_process=lambda instance, created: calls.append(("post", instance.remote_ref, created)),
            post_sync=lambda stats: calls.append(("sync", stats["add"])),
        )
        client = FakeClient.single(
            "branches", {"id": "b1", "name": "B", "code": "AF01", "countries": [{"iso_code2": "AF"}]}
        )
        engine(client).run(mapping)
        assert calls == [("m2m", 1, "b1"), ("post", "b1", True), ("sync", 1)]

    @pytest.mark.parametrize("hook", ["prepare", "m2m_hook", "post_process"])
    def test_sync_error_from_a_hook_fails_only_the_record(self, hook):
        class CustomSyncError(SyncError):
            pass

        def fail_n1(*args):
            if any(
                getattr(arg, "remote_ref", None) == "n1" or (isinstance(arg, dict) and arg.get("id") == "n1")
                for arg in args
            ):
                raise CustomSyncError("type mismatch")
            return args[1] if hook == "prepare" else None

        client = FakeClient.single("nations", nation("n1", "AF"), nation("n2", "UA"))
        stats = new_stats()
        with pytest.raises(CustomSyncError, match="'n1': type mismatch"):
            engine(client, error_class=CustomSyncError).run(mappings.nations(**{hook: fail_n1}), stats=stats)
        assert list(Nation.objects.values_list("remote_ref", flat=True)) == ["n2"]
        assert stats["add"] == 1
        assert len(stats["errors"]) == 1

    def test_post_process_skip_rolls_back_record(self):
        def skip(instance, created):
            raise SkipRecordError("not wanted")

        client = FakeClient.single("nations", nation("n1", "AF"))
        assert engine(client).run(mappings.nations(post_process=skip))["add"] == 0
        assert not Nation.objects.exists()


class TestErrors:
    def test_record_errors_are_collected_and_raised(self):
        store = InMemoryStore()
        client = FakeClient.single("projects", {"id": "p1", "status": "x", "branch_code": "AF01"})  # no "name"
        with pytest.raises(SyncError, match="Failed to sync DB record 'p1'"):
            engine(client, store=store).run(mappings.projects())
        assert store.last_sync(Project) is None

    def test_all_records_processed_before_raising(self):
        Branch.objects.create(remote_ref="b1", title="B", short_code="AF01")
        bad = {"id": "p1", "status": "x", "branch_code": "AF01", "name": "P", "amount": "lots"}
        good = {"id": "p2", "status": "x", "branch_code": "AF01", "name": "P"}
        stats = {"errors": [], "add": 0, "upd": 0}
        with pytest.raises(SyncError):
            engine(FakeClient.single("projects", bad, good)).run(mappings.projects(), stats=stats)
        assert stats["add"] == 1
        assert len(stats["errors"]) == 1

    def test_remote_error(self):
        client = FakeClient({"nations": [[nation("n1", "AF")], [nation("n2", "UA")]]}, fail_after=1)
        stats = {"errors": [], "add": 0, "upd": 0}
        with pytest.raises(CustomSyncError, match="API Error fetching 'nations': page 1 failed"):
            engine(client, error_class=CustomSyncError).run(mappings.nations(), stats=stats)
        assert stats["errors"] == ["API Error fetching 'nations': page 1 failed"]

    def test_unlisted_remote_error_propagates(self):
        client = FakeClient({"nations": [[nation("n1", "AF")]]}, fail_after=0)
        with pytest.raises(FakeRemoteError):
            SyncEngine(client, lock=no_lock).run(mappings.nations())

    def test_deferred_and_post_sync_skipped_on_error(self):
        calls = []
        client = FakeClient.single(
            "nodes",
            {"id": "root", "name": "root"},
            {"id": "leaf", "name": "leaf", "parent": "root"},
            {"id": "bad", "name": None},  # NOT NULL violation
        )
        with pytest.raises(SyncError):
            engine(client).run(mappings.nodes(post_sync=calls.append))
        assert calls == []
        assert Node.objects.get(remote_ref="leaf").parent is None


class TestDelta:
    def test_full_sync_params(self):
        client = FakeClient()
        engine(client).run(mappings.nations(), delta=True)
        assert client.calls == [("nations", {"format": "json"})]

    def test_delta_uses_last_sync(self):
        store = InMemoryStore()
        store.dates["demo.nation"] = datetime(2026, 3, 4, 23, 0, tzinfo=UTC)
        client = FakeClient()
        sync = engine(client, store=store)
        sync.run(mappings.nations(), delta=True)
        sync.run(mappings.nations(), delta=False)
        assert client.calls[0] == ("nations", {"format": "json", "updated_after": "2026-03-04"})
        assert client.calls[1] == ("nations", {"format": "json"})

    def test_successful_run_is_registered(self):
        store = InMemoryStore()
        engine(FakeClient(), store=store).run(mappings.nations())
        assert store.last_sync(Nation) is not None

    def test_endpoint_without_delta_param(self):
        store = InMemoryStore()
        store.register_sync(Category, at=timezone.now())
        client = FakeClient()
        engine(client, store=store).run(mappings.categories(), delta=True)
        assert client.calls == [("categories", {})]

    def test_checkpoint_is_run_start(self):
        """A remote change made while the run is in progress must be fetched again by the next delta sync."""
        store = InMemoryStore()
        fetched_at = []

        class SlowClient(FakeClient):
            def get(self, path, params=None):
                fetched_at.append(timezone.now())
                yield from super().get(path, params)

        before = timezone.now()
        engine(SlowClient.single("nations", nation("n1", "AF")), store=store).run(mappings.nations())
        assert before <= store.last_sync(Nation) <= fetched_at[0]

    def test_delta_params_built_under_lock(self):
        """A run waiting on the lock uses the checkpoint written by the run that held it."""
        store = InMemoryStore()
        store.dates["demo.nation"] = datetime(2026, 3, 1, tzinfo=UTC)

        @contextmanager
        def lock(key):
            store.dates["demo.nation"] = datetime(2026, 3, 9, tzinfo=UTC)  # the other run finished meanwhile
            yield

        client = FakeClient()
        engine(client, store=store, lock=lock).run(mappings.nations(), delta=True)
        assert client.calls == [("nations", {"format": "json", "updated_after": "2026-03-09"})]

    def test_failed_run_keeps_previous_checkpoint(self):
        store = InMemoryStore()
        previous = datetime(2026, 3, 1, tzinfo=UTC)
        store.dates["demo.project"] = previous
        client = FakeClient.single("projects", {"id": "p1", "status": "x", "branch_code": "AF01"})  # no "name"
        with pytest.raises(SyncError):
            engine(client, store=store).run(mappings.projects())
        assert store.last_sync(Project) == previous

    def test_custom_delta_format(self):
        store = InMemoryStore()
        store.dates["demo.nation"] = datetime(2026, 3, 4, 23, 0, tzinfo=UTC)
        endpoint = Endpoint("nations", delta_param="since", delta_format=lambda d: d.isoformat())
        mapping = replace(mappings.nations(), endpoint=endpoint)
        assert engine(FakeClient(), store=store).params(mapping, delta=True) == {"since": "2026-03-04T23:00:00+00:00"}


class TestLocking:
    def test_lock_key(self):
        keys = []

        @contextmanager
        def lock(key):
            keys.append(key)
            yield

        engine(FakeClient(), lock=lock, lock_prefix="sync").run(mappings.nations())
        assert keys == ["sync:nation"]

    def test_cache_lock_uses_backend_lock(self, monkeypatch):
        from hope_sync import engine as engine_module

        class Cache:
            def lock(self, key):
                return f"lock:{key}"

        monkeypatch.setattr(engine_module, "cache", Cache())
        assert cache_lock("k") == "lock:k"

    def test_cache_lock_without_backend_lock_raises(self):
        with pytest.raises(ImproperlyConfigured, match="LocMemCache has no lock()"):
            cache_lock("k")

    def test_default_lock_needs_a_backend_lock(self):
        client = FakeClient.single("nations", nation("n1", "AF"))
        with pytest.raises(ImproperlyConfigured):
            SyncEngine(client).run(mappings.nations())
        assert not Nation.objects.exists()

    def test_no_lock(self):
        with no_lock("k"):
            pass


def test_run_many_in_order(caplog):
    client = FakeClient(
        {
            "nations": [[nation("n1", "AF")]],
            "branches": [[{"id": "b1", "name": "B", "code": "AF01", "countries": [{"iso_code2": "AF"}]}]],
        }
    )
    with caplog.at_level(logging.INFO):
        result = engine(client, source="HOPE core").run_many([mappings.nations(), mappings.branches()])
    assert result == {
        "nations": {"errors": [], "add": 1, "upd": 0, "skip": 0},
        "branches": {"errors": [], "add": 1, "upd": 0, "skip": 0},
    }
    assert "Start fetching 'nation' data from HOPE core..." in caplog.text
    assert Branch.objects.get().nations.count() == 1


class TestPrepare:
    def test_prepare_changes_values_inside_transaction(self):
        seen = []

        def prepare(record, defaults):
            seen.append(transaction.get_connection().in_atomic_block)
            return {**defaults, "name": defaults["name"].upper()}

        engine(FakeClient.single("nations", nation("n1", "af"))).run(mappings.nations(prepare=prepare))
        assert Nation.objects.get().name == "AF"
        assert seen == [True]

    def test_prepare_error_fails_record_and_rolls_back(self):
        def prepare(record, defaults):
            if record["id"] == "n1":
                raise ValueError("type mismatch")
            return defaults

        client = FakeClient.single("nations", nation("n1", "AF"), nation("n2", "UA"))
        stats = {"errors": [], "add": 0, "upd": 0, "skip": 0}
        with pytest.raises(SyncError, match="Failed to sync DB record 'n1': type mismatch"):
            engine(client).run(mappings.nations(prepare=prepare), stats=stats)
        assert list(Nation.objects.values_list("remote_ref", flat=True)) == ["n2"]
        assert stats["add"] == 1

    def test_prepare_skip(self):
        def prepare(record, defaults):
            raise SkipRecordError("not now")

        stats = engine(FakeClient.single("nations", nation("n1", "AF"))).run(mappings.nations(prepare=prepare))
        assert stats == {"errors": [], "add": 0, "upd": 0, "skip": 1}
        assert not Nation.objects.exists()
