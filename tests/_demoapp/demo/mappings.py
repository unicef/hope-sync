"""Sample mappings over the demo models, mirroring the shapes the library has to support."""

from typing import Any

from hope_sync import SELF, Endpoint, Field, ForeignKey, ManyToMany, SyncMapping, copy_fields

from .models import Branch, Category, Nation, Node, Project


def nations(**kwargs: Any) -> SyncMapping[Nation]:
    return SyncMapping(
        name="nations",
        model=Nation,
        endpoint=Endpoint("nations", params={"format": "json"}, delta_param="updated_after"),
        reference_id="remote_ref",
        fields={"name": "name", "alpha2": "iso_code2"},
        **kwargs,
    )


def categories(**kwargs: Any) -> SyncMapping[Category]:
    return SyncMapping(
        name="categories",
        model=Category,
        endpoint=Endpoint("categories"),
        reference_id="remote_ref",
        fields={"label": "name"},
        **kwargs,
    )


def branches(**kwargs: Any) -> SyncMapping[Branch]:
    return SyncMapping(
        name="branches",
        model=Branch,
        endpoint=Endpoint("branches", delta_param="updated_after"),
        reference_id="remote_ref",
        depends_on=("nations",),
        fields={
            "title": "name",
            "short_code": Field("code", required=True),
            "active": Field(default=True),
            "nations": ManyToMany(
                Nation, source="countries", item_key="iso_code2", lookup="alpha2", case_insensitive=True
            ),
        },
        should_process=lambda record, options: bool(record.get("active", True)),
        **kwargs,
    )


def projects(fields: dict[str, Any] | None = None, **kwargs: Any) -> SyncMapping[Project]:
    return SyncMapping(
        name="projects",
        model=Project,
        endpoint=Endpoint("projects", delta_param="modified_after"),
        reference_id="remote_ref",
        depends_on=("branches", "categories"),
        fields=fields
        or {
            **copy_fields("status"),
            "title": Field("name", required=True),
            "budget": Field("amount", transform=int),
            "branch": ForeignKey(Branch, source="branch_code", lookup="short_code", required=True),
            "category": ForeignKey("demo.Category", source="category", lookup="remote_ref", on_missing="null"),
        },
        **kwargs,
    )


def nodes(**kwargs: Any) -> SyncMapping[Node]:
    return SyncMapping(
        name="nodes",
        model=Node,
        endpoint=Endpoint("nodes"),
        reference_id="remote_ref",
        fields={
            "name": "name",
            "extras": Field(default={}),
            "parent": ForeignKey(SELF, source="parent", lookup="remote_ref", deferred=True, on_missing="skip"),
        },
        **kwargs,
    )
