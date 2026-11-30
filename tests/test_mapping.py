import pytest
from demo import mappings
from demo.models import Category, Node, Project

from hope_sync import SELF, Endpoint, Field, ForeignKey, ManyToMany, SyncMapping, copy_fields, read


def test_read_plain_and_dotted():
    record = {"a": 1, "nested": {"b": {"c": 2}}, "x.y": 3}
    assert read(record, "a") == 1
    assert read(record, "nested.b.c") == 2
    assert read(record, "x.y") == 3  # exact key wins over the path
    assert read(record, "missing") is None
    assert read(record, "nested.b.missing", default=0) == 0


def test_read_required_raises():
    with pytest.raises(KeyError):
        read({}, "a", required=True)


def test_read_copies_mutable_default():
    default = {"k": []}
    value = read({}, "a", default=default)
    assert value == default
    assert value is not default


@pytest.mark.parametrize(
    ("spec", "record", "expected"),
    [
        (Field(), {"name": "n"}, "n"),
        (Field("other"), {"other": "o"}, "o"),
        (Field(default=1), {}, 1),
        (Field(default=1), {"name": None}, None),  # default only for an absent key, like dict.get
        (Field(transform=int), {"name": "42"}, 42),
        (Field(transform=int), {"name": None}, None),  # transform skipped for None
    ],
)
def test_field_value(spec, record, expected):
    assert spec.value(record, "name") == expected


def test_shorthand_and_copy_fields():
    mapping = SyncMapping(
        name="c",
        model=Category,
        endpoint=Endpoint("c"),
        reference_id="remote_ref",
        fields={"label": "name", **copy_fields("remote_ref")},
    )
    assert mapping.fields == {"label": Field("name"), "remote_ref": Field()}


def test_spec_groups():
    mapping = mappings.projects()
    assert [name for name, _ in mapping.values] == ["status", "title", "budget"]
    assert [name for name, _ in mapping.foreign_keys] == ["branch", "category"]
    assert mappings.nodes().deferred[0][0] == "parent"
    assert mappings.branches().many_to_many[0][0] == "nations"


def test_related_model():
    mapping = mappings.nodes()
    assert mapping.related_model(SELF) is Node
    assert mapping.related_model("demo.Category") is Category
    assert mapping.related_model(Project) is Project


def test_deferred_error_not_allowed():
    with pytest.raises(ValueError, match="deferred"):
        SyncMapping(
            name="n",
            model=Node,
            endpoint=Endpoint("n"),
            reference_id="remote_ref",
            fields={
                "parent": ForeignKey(SELF, source="parent", lookup="remote_ref", deferred=True, on_missing="error")
            },
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"reference_id": "nope", "fields": {}},
        {"reference_id": "remote_ref", "fields": {"nope": "x"}},
        {"reference_id": "remote_ref", "fields": {"parent": ForeignKey(SELF, source="p", lookup="nope")}},
        {"reference_id": "remote_ref", "fields": {"parent": ManyToMany(Category, source="p", lookup="nope")}},
    ],
)
def test_validate(kwargs):
    mapping = SyncMapping(name="n", model=Node, endpoint=Endpoint("n"), **kwargs)
    with pytest.raises(ValueError, match="Invalid mapping 'n'"):
        mapping.validate()


def test_sample_mappings_are_valid():
    for factory in (mappings.nations, mappings.categories, mappings.branches, mappings.projects, mappings.nodes):
        factory().validate()
