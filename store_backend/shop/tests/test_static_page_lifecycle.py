# ruff: noqa: PLR2004
"""The Owner creates, publishes, edits and deletes Static pages (ADR 0013)."""

from http import HTTPStatus

import pytest
from django.contrib.contenttypes.models import ContentType
from django.test import Client

from store_backend.shop.models import ConsentRecord
from store_backend.shop.models import StaticPage
from store_backend.shop.models import StaticPageVersion
from store_backend.shop.tests.conftest import Guest
from store_backend.shop.tests.test_checkout import CHECKOUT
from store_backend.shop.tests.test_checkout import fill
from store_backend.shop.tests.test_checkout import payload
from store_backend.staff.models import ApprovedVersion
from store_backend.staff.models import PendingChange

pytestmark = pytest.mark.django_db

STORE = "/api/store/static-pages"
ADMIN = "/api/admin/static-pages"


@pytest.fixture
def boss(owner, api_for):
    return api_for(owner, enrol=True)


def ok(response, status=HTTPStatus.OK):
    assert response.status_code == status, response.content
    return response.json()


def create(boss, title="Beden Rehberi", **values):
    data = {"title": title, "body": "Ölçüler", **values}
    return ok(boss.post(ADMIN, data), HTTPStatus.CREATED)


# --- drafts -----------------------------------------------------------------------


def test_a_new_page_is_a_draft_with_an_address_made_from_its_title(boss):
    page = create(boss, title="Mağazalarımız Şişli", body="")

    assert page["status"] == "draft"
    assert page["slug"] == "magazalarimiz-sisli"
    assert page["title"] == "Mağazalarımız Şişli"
    assert page["body"] == ""
    assert page["is_required"] is False
    assert page["version"] is None
    assert ok(boss.get(f"{ADMIN}/{page['page']}")) == page


def test_the_list_holds_the_required_pages_and_the_new_ones(boss):
    page = create(boss)

    rows = ok(boss.get(ADMIN))

    assert [r["is_required"] for r in rows] == [True] * 7 + [False]
    required = rows[2]
    assert (required["page"], required["status"], required["version"]) == (
        "returns_withdrawal",
        "published",
        1,
    )
    assert rows[-1]["page"] == page["page"]
    assert rows[-1]["status"] == "draft"
    assert rows[-1]["has_pending_change"] is False
    assert rows[-1]["updated_at"]


@pytest.mark.parametrize("path", ["", "/{slug}", "/{slug}/versions/1"])
def test_shoppers_do_not_see_a_draft(boss, path):
    page = create(boss)

    response = Client().get(STORE + path.format(slug=page["slug"]))

    if path:
        assert response.status_code == HTTPStatus.NOT_FOUND
    else:
        assert page["page"] not in [r["page"] for r in response.json()]


# --- publishing -------------------------------------------------------------------


def publish(boss, page):
    return ok(boss.post(f"{ADMIN}/{page['page']}/publish"))


def unpublish(boss, page):
    return ok(boss.post(f"{ADMIN}/{page['page']}/unpublish"))


def versions(boss, page):
    rows = ok(boss.get(f"{ADMIN}/{page['page']}/versions"))
    return [r["version"] for r in rows]


def test_publishing_a_draft_shows_it_to_shoppers_as_version_one(boss):
    page = create(boss)

    live = publish(boss, page)

    assert (live["status"], live["version"]) == ("published", 1)
    assert live["published_at"]
    shown = ok(Client().get(f"{STORE}/{page['slug']}"))
    assert (shown["title"], shown["body"], shown["version"]) == (
        "Beden Rehberi",
        "Ölçüler",
        1,
    )
    assert page["page"] in [r["page"] for r in ok(Client().get(STORE))]


def test_a_page_without_text_cannot_be_published(boss):
    page = create(boss, body="")

    response = boss.post(f"{ADMIN}/{page['page']}/publish")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "body" in response.json()["fields"]
    assert ok(boss.get(f"{ADMIN}/{page['page']}"))["status"] == "draft"
    assert versions(boss, page) == []


def test_an_unpublished_page_is_gone_until_it_is_published_again(boss):
    page = create(boss)
    publish(boss, page)

    assert unpublish(boss, page)["status"] == "unpublished"
    for path in ("", "/versions/1"):
        response = Client().get(f"{STORE}/{page['slug']}{path}")
        assert response.status_code == HTTPStatus.NOT_FOUND
    assert page["page"] not in [r["page"] for r in ok(Client().get(STORE))]

    assert publish(boss, page)["status"] == "published"
    assert ok(Client().get(f"{STORE}/{page['slug']}"))["body"] == "Ölçüler"
    # The same text went live again, so there is nothing new to keep.
    assert versions(boss, page) == [1]


@pytest.mark.parametrize("through", ["static-pages", "approvals/static_page"])
def test_a_required_page_cannot_be_unpublished(boss, through):
    required = ok(boss.get(ADMIN))[0]
    pk = StaticPage.objects.get(key=required["page"]).pk
    ident = required["page"] if through == "static-pages" else pk

    response = boss.post(f"/api/admin/{through}/{ident}/unpublish")

    assert response.status_code == HTTPStatus.CONFLICT, response.content
    assert response.json()["code"] == "static_page_required"
    assert ok(Client().get(f"{STORE}/{required['slug']}"))


# --- saving -----------------------------------------------------------------------


def save(boss, page, **changes):
    return ok(boss.patch(f"{ADMIN}/{page['page']}", changes))


def shown(slug):
    return ok(Client().get(f"{STORE}/{slug}"))


def test_saving_a_draft_overwrites_it_and_keeps_its_address_and_no_version(boss):
    page = create(boss)

    saved = save(boss, page, title="Ölçü Tablosu", body="Yeni")

    assert (saved["title"], saved["body"]) == ("Ölçü Tablosu", "Yeni")
    assert saved["slug"] == "beden-rehberi"
    assert saved["version"] is None
    assert versions(boss, page) == []


def test_saving_a_published_page_goes_live_as_the_next_version(boss):
    page = create(boss)
    publish(boss, page)

    saved = save(boss, page, body="Yeni ölçüler")

    assert saved["version"] == 2
    assert shown(page["slug"])["body"] == "Yeni ölçüler"
    old = ok(Client().get(f"{STORE}/{page['slug']}/versions/1"))
    assert old["body"] == "Ölçüler"


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"body": "Ölçüler "}, "body"),
        ({"body": "  "}, "body"),
        ({"title": " "}, "title"),
    ],
)
def test_a_save_of_a_published_page_is_refused(boss, changes, field):
    page = create(boss)
    publish(boss, page)

    response = boss.patch(f"{ADMIN}/{page['page']}", changes)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content
    assert field in response.json()["fields"]
    assert shown(page["slug"])["body"] == "Ölçüler"
    assert versions(boss, page) == [1]


def test_an_unpublished_page_is_edited_without_a_version_until_it_goes_live(boss):
    page = create(boss)
    publish(boss, page)
    unpublish(boss, page)

    save(boss, page, body="Sonraki")

    assert versions(boss, page) == [1]
    publish(boss, page)
    assert versions(boss, page) == [2, 1]
    assert shown(page["slug"])["body"] == "Sonraki"


def test_a_required_page_is_saved_the_same_way(boss):
    required = ok(boss.get(ADMIN))[0]

    saved = save(boss, required, body="Yeni sözleşme")

    assert saved["version"] == 2
    assert shown(required["slug"])["body"] == "Yeni sözleşme"


def test_saving_a_seeded_page_unchanged_is_refused(boss):
    page = ok(boss.get(f"{ADMIN}/returns_withdrawal"))

    response = boss.patch(
        f"{ADMIN}/returns_withdrawal",
        {"title": page["title"], "body": page["body"]},
    )

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content
    assert "body" in response.json()["fields"]


def approve_change(boss, owner, page, **payload):
    """Approve a change held for a published page. Staff hold them too, but this one is
    put there by hand."""
    item = StaticPage.objects.get(key=page["page"])
    hold_change(owner, item, **payload)
    return boss.post(f"/api/admin/approvals/static_page/{item.pk}/approve")


def hold_change(owner, item, **payload):
    PendingChange.objects.create(
        content_type=ContentType.objects.get_for_model(StaticPage),
        object_id=item.pk,
        payload=payload,
        submitted_by=owner,
    )


def test_an_approved_change_goes_live_as_the_next_version(boss, owner):
    page = create(boss)
    publish(boss, page)

    ok(approve_change(boss, owner, page, title="Beden Rehberi", body="Onaylı"))

    assert (shown(page["slug"])["body"], shown(page["slug"])["version"]) == (
        "Onaylı",
        2,
    )
    assert versions(boss, page) == [2, 1]


def test_a_change_that_empties_a_page_is_not_approved(boss, owner):
    page = create(boss)
    publish(boss, page)

    response = approve_change(boss, owner, page, title="Beden Rehberi", body="")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content
    assert shown(page["slug"])["body"] == "Ölçüler"


def test_the_version_list_is_the_only_history_a_page_keeps(boss):
    page = create(boss)
    publish(boss, page)

    pages = ContentType.objects.get_for_model(StaticPage)
    assert not ApprovedVersion.objects.filter(content_type=pages).exists()


def test_the_old_save_keeps_the_dashboard_draft_in_step(boss):
    ok(
        boss.post(
            "/api/admin/legal-pages/returns_withdrawal/versions",
            {"title": "İade", "body": "Eski yoldan"},
        ),
        HTTPStatus.CREATED,
    )

    page = ok(boss.get(f"{ADMIN}/returns_withdrawal"))

    assert (page["title"], page["body"], page["version"]) == ("İade", "Eski yoldan", 2)


def test_the_old_save_reaches_only_required_pages(boss):
    page = create(boss)

    response = boss.post(
        f"/api/admin/legal-pages/{page['page']}/versions",
        {"title": "X", "body": "Y"},
    )

    assert response.status_code == HTTPStatus.NOT_FOUND


# --- addresses --------------------------------------------------------------------

STOREFRONT_ROUTES = [
    "admin",
    "api",
    "ara",
    "collections",
    "hesap",
    "iletisim",
    "kampanyalar",
    "kategori",
    "media",
    "odeme",
    "search",
    "sepet",
    "siparis-onayi",
    "siparis-takip",
    "stok-bildirimi",
    "urun",
    "yasal",
]


def move(boss, page, slug):
    return ok(boss.put(f"{ADMIN}/{page['page']}/slug", {"slug": slug}))


def refused_slug(response):
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content
    assert "slug" in response.json()["fields"]


def test_the_owner_types_the_address_of_a_new_page(boss):
    assert create(boss, slug=" magazalar ")["slug"] == "magazalar"


@pytest.mark.parametrize(
    "slug",
    ["Magaza", "a/b", "a--b", "a" * 101, "iade-ve-cayma-kosullari", *STOREFRONT_ROUTES],
)
def test_a_new_page_cannot_take_a_bad_reserved_or_used_address(boss, slug):
    response = boss.post(ADMIN, {"title": "X", "slug": slug})

    refused_slug(response)
    assert len(ok(boss.get(ADMIN))) == 7


@pytest.mark.parametrize("slug", ["hesap", "kategori"])
def test_an_existing_page_cannot_move_to_a_reserved_address(boss, slug):
    page = create(boss)

    refused_slug(boss.put(f"{ADMIN}/{page['page']}/slug", {"slug": slug}))


def test_a_taken_or_reserved_automatic_address_gets_a_number(boss):
    first = create(boss, title="Sepet")
    second = create(boss, title="Sepet")

    assert (first["slug"], second["slug"]) == ("sepet-2", "sepet-3")


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("!!!", "sayfa"),
        ("a_b -- c", "a-b-c"),
        ("x" * 200, "x" * 100),
    ],
)
def test_the_automatic_address_is_always_usable(boss, title, slug):
    assert create(boss, title=title)["slug"] == slug


def test_a_numbered_long_address_still_fits(boss):
    create(boss, title="x" * 200)

    assert create(boss, title="x" * 200)["slug"] == "x" * 98 + "-2"


def test_clearing_the_address_makes_a_new_one_from_the_current_title(boss):
    page = create(boss)
    save(boss, page, title="Ölçü Tablosu")

    assert move(boss, page, "")["slug"] == "olcu-tablosu"
    # Clearing again changes nothing, and is not an error.
    assert move(boss, page, "")["slug"] == "olcu-tablosu"


def test_a_page_never_published_leaves_no_redirect_and_frees_the_address(boss):
    page = create(boss)

    moved = move(boss, page, "olculer")

    assert moved["redirects"] == []
    assert create(boss, slug="beden-rehberi")["slug"] == "beden-rehberi"


def test_every_earlier_published_address_redirects_to_the_current_one(boss):
    page = create(boss, slug="a")
    publish(boss, page)
    move(boss, page, "b")

    moved = move(boss, page, "c")

    assert moved["redirects"] == ["a", "b"]
    for slug in ("a", "b", "c"):
        assert shown(slug)["slug"] == "c"
    refused_slug(boss.post(ADMIN, {"title": "X", "slug": "a"}))


def test_only_addresses_that_were_live_redirect(boss):
    page = create(boss, slug="a")
    publish(boss, page)
    unpublish(boss, page)
    move(boss, page, "b")

    moved = move(boss, page, "c")

    assert moved["redirects"] == ["a"]
    publish(boss, page)
    assert move(boss, page, "d")["redirects"] == ["a", "c"]


def test_the_old_endpoint_still_refuses_an_empty_address(boss):
    response = boss.put(
        "/api/admin/legal-pages/returns_withdrawal/slug",
        {"slug": " "},
    )

    refused_slug(response)


@pytest.mark.parametrize("published", [False, True])
def test_the_old_address_change_reaches_only_required_pages(boss, published):
    page = create(boss)
    if published:
        publish(boss, page)

    response = boss.put(
        f"/api/admin/legal-pages/{page['page']}/slug",
        {"slug": "olculer"},
    )

    assert response.status_code == HTTPStatus.NOT_FOUND, response.content
    assert ok(boss.get(f"{ADMIN}/{page['page']}"))["slug"] == "beden-rehberi"


def test_the_old_read_by_address_shows_any_published_page(boss):
    page = create(boss)
    publish(boss, page)

    found = ok(Client().get(f"/api/store/legal-pages/{page['slug']}"))

    assert found["page"] == page["page"]
    listed = ok(Client().get("/api/store/legal-pages"))
    assert page["page"] not in [r["page"] for r in listed]
    assert page["page"] not in [
        r["page"] for r in ok(boss.get("/api/admin/legal-pages"))
    ]


# --- menus ------------------------------------------------------------------------

MENU = "/api/admin/menus/header"


def link_to(boss, page, **values):
    item = {"target_type": "static_page", "static_page": page["page"], **values}
    return ok(boss.put(MENU, {"items": [item]}))["items"]


def header():
    items = ok(Client().get("/api/store/menus"))["header"]
    return [(i["label"], i["url"]) for i in items]


def test_a_menu_item_shows_while_its_page_is_published_and_follows_it(boss):
    page = create(boss)
    saved = link_to(boss, page)[0]

    assert (saved["target_label"], saved["not_shown_reason"]) == (
        "Beden Rehberi",
        "target_not_public",
    )
    assert header() == []

    publish(boss, page)
    assert header() == [("Beden Rehberi", "/beden-rehberi")]

    save(boss, page, title="Ölçü Tablosu")
    move(boss, page, "olculer")
    assert header() == [("Ölçü Tablosu", "/olculer")]

    unpublish(boss, page)
    assert header() == []


def test_a_required_page_is_linked_at_its_own_address(boss):
    link_to(boss, {"page": "returns_withdrawal"})

    assert header() == [("İade ve Cayma Koşulları", "/iade-ve-cayma-kosullari")]


def test_a_menu_cannot_point_at_a_page_that_does_not_exist(boss):
    item = {"target_type": "static_page", "static_page": "yok"}

    response = boss.put(MENU, {"items": [item]})

    assert response.json()["code"] == "menu_unknown_target"


def test_the_menu_picker_finds_any_page(boss):
    page = create(boss)

    found = ok(boss.get("/api/admin/menu-targets?q=beden"))

    assert [m["legal_page"] for m in found] == [page["page"]]


# --- the sitemap ------------------------------------------------------------------


def test_the_sitemap_lists_published_pages_only(boss):
    page = create(boss)
    create(boss, title="Taslak")
    publish(boss, page)

    sitemap = Client().get("/sitemap.xml").content.decode()

    assert "/beden-rehberi</loc>" in sitemap
    assert "/iade-ve-cayma-kosullari</loc>" in sitemap
    assert "taslak" not in sitemap
    assert "/yasal" not in sitemap


# --- deleting ---------------------------------------------------------------------


def delete(boss, page):
    return boss.delete(f"{ADMIN}/{page['page']}")


def test_deleting_a_page_removes_it_and_frees_all_its_addresses(boss):
    page = create(boss, slug="a")
    publish(boss, page)
    move(boss, page, "b")

    response = delete(boss, page)

    assert response.status_code == HTTPStatus.NO_CONTENT, response.content
    assert boss.get(f"{ADMIN}/{page['page']}").status_code == HTTPStatus.NOT_FOUND
    for slug in ("a", "b"):
        assert Client().get(f"{STORE}/{slug}").status_code == HTTPStatus.NOT_FOUND
        assert create(boss, slug=slug)["slug"] == slug
    assert not StaticPageVersion.objects.filter(page=page["page"]).exists()


def test_a_page_in_a_menu_is_not_deleted(boss):
    page = create(boss)
    item = {"target_type": "static_page", "static_page": page["page"]}
    ok(boss.put(MENU, {"items": [item, {**item, "is_hidden": True}]}))

    response = delete(boss, page)

    assert response.status_code == HTTPStatus.CONFLICT, response.content
    assert response.json()["code"] == "static_page_in_menu"
    assert "2 menü öğesi" in response.json()["message"]
    assert ok(boss.get(f"{ADMIN}/{page['page']}"))["slug"] == page["slug"]


def test_a_page_with_a_pending_change_is_not_deleted(boss, owner):
    page = create(boss)
    publish(boss, page)
    item = StaticPage.objects.get(key=page["page"])
    hold_change(owner, item, title=page["title"], body="Bekleyen")

    response = delete(boss, page)

    assert response.status_code == HTTPStatus.CONFLICT, response.content
    assert response.json()["code"] == "approval_has_pending_change"
    assert ok(boss.get(f"{ADMIN}/{page['page']}"))["has_pending_change"] is True
    # Its address can still change meanwhile.
    assert move(boss, page, "olculer")["slug"] == "olculer"


def test_a_required_page_is_not_deleted(boss):
    required = ok(boss.get(ADMIN))[0]

    response = delete(boss, required)

    assert response.status_code == HTTPStatus.CONFLICT, response.content
    assert response.json()["code"] == "static_page_required"
    assert shown(required["slug"])


# --- consent ----------------------------------------------------------------------


def test_consent_records_only_the_required_pages(boss, shop):
    _, variants = shop
    publish(boss, create(boss))
    guest = Guest()
    fill(guest, variants["M"], 1)
    versions = ok(Client().get("/api/store/settings"))["required_page_versions"]

    response = guest.post(CHECKOUT, payload())

    assert response.status_code == HTTPStatus.CREATED, response.content
    required = {r["page"] for r in ok(boss.get(ADMIN)) if r["is_required"]}
    assert set(versions) == required
    assert set(ConsentRecord.objects.get().required_page_versions) == required


# --- the Audit log ----------------------------------------------------------------


def test_every_step_on_a_page_is_in_the_audit_log(boss):
    page = create(boss)
    publish(boss, page)
    save(boss, page, body="Yeni")
    move(boss, page, "olculer")
    unpublish(boss, page)
    delete(boss, page)

    entries = ok(boss.get("/api/admin/audit-log"))["items"]

    ours = [e for e in reversed(entries) if "Beden Rehberi" in e["summary"]]
    assert [e["action"] for e in ours] == [
        "approval_edited",
        "approval_published",
        "approval_edited",
        "static_page_slug_changed",
        "approval_unpublished",
        "static_page_deleted",
    ]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("patch", "/returns_withdrawal"),
        ("post", "/returns_withdrawal/submit"),
        ("post", "/returns_withdrawal/publish"),
        ("post", "/returns_withdrawal/unpublish"),
        ("delete", "/returns_withdrawal"),
        ("put", "/returns_withdrawal/slug"),
    ],
)
def test_staff_are_refused_what_only_the_owner_does_to_a_required_page(
    staff_user,
    api_for,
    method,
    path,
):
    """Staff read pages and draft new ones (test_static_page_staff.py), but a Required
    page is the Owner's, and so are publishing, unpublishing and deleting."""
    body = (
        {"slug": "baska-adres"} if path.endswith("/slug") else {"body": "Başka metin"}
    )
    call = getattr(api_for(staff_user), method)
    response = call(ADMIN + path) if method == "delete" else call(ADMIN + path, body)

    assert response.status_code == HTTPStatus.FORBIDDEN
