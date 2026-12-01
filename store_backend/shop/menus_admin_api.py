"""The Owner's Menu builder API: read a Menu for editing, save the whole tree."""

from __future__ import annotations

from typing import Literal

from ninja import Router
from ninja import Schema

from store_backend.api.permissions import requires
from store_backend.services import menu_admin
from store_backend.staff.permissions import Perm

router = Router(tags=["menus"])

Target = Literal[
    "category",
    "product",
    "brand",
    "collection",
    "campaign_page",
    "static_page",
    # The old name of "static_page": still accepted, and still what responses say.
    "legal_page",
    "builtin",
    "url",
    "group",
]


class MenuItemIn(Schema):
    """One item and the items under it. List order is Menu order."""

    target_type: Target
    category_id: int | None = None
    product_id: int | None = None
    brand_id: int | None = None
    collection_id: int | None = None
    campaign_page_id: int | None = None
    include_subcategories: bool = False
    static_page: str | None = None
    # The old name of `static_page`, ignored when that is sent.
    legal_page: str | None = None
    builtin: str | None = None
    url: str | None = None
    label: str = ""
    is_hidden: bool = False
    children: list[MenuItemIn] = []


class MenuIn(Schema):
    items: list[MenuItemIn]


class MenuItemOut(Schema):
    target_type: Target
    category_id: int | None
    product_id: int | None
    brand_id: int | None
    collection_id: int | None
    campaign_page_id: int | None
    include_subcategories: bool
    # Null while responses use the old name, `legal_page`.
    static_page: str | None = None
    legal_page: str | None
    builtin: str | None
    url: str | None
    label: str
    is_hidden: bool
    target_label: str
    link: str | None
    not_shown_reason: (
        Literal["hidden", "parent_not_shown", "target_not_public", "target_missing"]
        | None
    )
    children: list[MenuItemOut]


class MenuOut(Schema):
    key: str
    depth_limit: int
    items: list[MenuItemOut]


def _from_api(items: list[dict]) -> list[dict]:
    """Request items in the service's names: either name of a Static page target."""
    return [
        {
            **{k: v for k, v in item.items() if k != "legal_page"},
            "target_type": (
                "static_page"
                if item["target_type"] == "legal_page"
                else item["target_type"]
            ),
            "static_page": item["static_page"] or item["legal_page"],
            "children": _from_api(item["children"]),
        }
        for item in items
    ]


def _old_names(match: dict) -> dict:
    """A Static page target as responses name it until the Dashboard has moved over."""
    return {
        **match,
        "target_type": (
            "legal_page"
            if match["target_type"] == "static_page"
            else match["target_type"]
        ),
        "legal_page": match["static_page"],
        "static_page": None,
    }


def _to_api(items: list[dict]) -> list[dict]:
    return [
        {**_old_names(item), "children": _to_api(item["children"])} for item in items
    ]


def _menu_out(menu: dict) -> dict:
    return {**menu, "items": _to_api(menu["items"])}


@router.get(
    "/menus/{key}",
    auth=requires(Perm.MANAGE_MENUS),
    operation_id="menus_get_for_editing",
    response=MenuOut,
)
def get_menu(request, key: str):
    """The saved tree with hidden and non-public items, each flagged with why it is
    not shown."""
    return _menu_out(menu_admin.for_editing(key))


@router.put(
    "/menus/{key}",
    auth=requires(Perm.MANAGE_MENUS),
    operation_id="menus_save",
    response=MenuOut,
)
def save_menu(request, key: str, data: MenuIn):
    """Replace the whole tree atomically. Live at once; written to the Audit log."""
    items = _from_api(data.model_dump()["items"])
    return _menu_out(menu_admin.save(request.auth, key, items))


class MenuTargetOut(Schema):
    """A match for the builder's target picker; spread it into an item as it is."""

    target_type: Literal[
        "category",
        "product",
        "brand",
        "collection",
        "campaign_page",
        "static_page",
        "legal_page",
    ]
    target_label: str
    category_id: int | None
    product_id: int | None
    brand_id: int | None
    collection_id: int | None
    campaign_page_id: int | None
    static_page: str | None = None
    legal_page: str | None


@router.get(
    "/menu-targets",
    auth=requires(Perm.MANAGE_MENUS),
    operation_id="menus_search_targets",
    response=list[MenuTargetOut],
)
def search_menu_targets(request, q: str = ""):
    """Categories, Static pages, Products, Brands, Collections and Campaign pages
    matching `q` by name."""
    return [_old_names(t) for t in menu_admin.search_targets(q)]
