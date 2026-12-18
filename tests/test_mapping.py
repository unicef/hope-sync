import pytest
from demo import mappings
from demo.models import Branch, Category, Nation, Node

from hope_sync import Endpoint, Field, ForeignKey, ManyToMany, SyncMapping, copy_fields, read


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


def test_related_model_is_read_from_the_model_field():
    assert mappings.nodes().related_model("parent") is Node  # relation to the model itself
    assert mappings.projects().related_model("category") is Category  # declared as "demo.Category"
    assert mappings.branches().related_model("nations") is Nation


def test_reverse_many_to_many_is_valid():
    mapping = SyncMapping(
        name="n",
        model=Nation,
        endpoint=Endpoint("n"),
        reference_id="remote_ref",
        fields={"branches": ManyToMany(source="branches", lookup="short_code")},
    )
    mapping.validate()
    assert mapping.related_model("branches") is Branch


def test_related_model_of_a_plain_field():
    with pytest.raises(ValueError, match="name is not a relation"):
        mappings.nodes().related_model("name")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"reference_id": "nope", "fields": {}},
        {"reference_id": "remote_ref", "fields": {"nope": "x"}},
        {"reference_id": "remote_ref", "fields": {"parent": ForeignKey(source="p", lookup="nope")}},
    ],
    ids=["reference_id", "field", "lookup"],
)
def test_validate(kwargs):
    mapping = SyncMapping(name="n", model=Node, endpoint=Endpoint("n"), **kwargs)
    with pytest.raises(ValueError, match="Invalid mapping 'n'"):
        mapping.validate()


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"name": ForeignKey(source="p", lookup="remote_ref")}, "name is not a foreign key"),
        ({"parent": ManyToMany(source="p", lookup="remote_ref")}, "parent is not a many-to-many field"),
    ],
)
def test_validate_relation_kind(fields, error):
    mapping = SyncMapping(name="n", model=Node, endpoint=Endpoint("n"), reference_id="remote_ref", fields=fields)
    with pytest.raises(ValueError, match=f"Invalid mapping 'n': {error}"):
        mapping.validate()


def test_sample_mappings_are_valid():
    for factory in (mappings.nations, mappings.categories, mappings.branches, mappings.projects, mappings.nodes):
        factory().validate()
