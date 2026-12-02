"""Legal page was renamed to Static page. The new API names are served beside the old
ones until the Storefront and Dashboard have moved over (ADR 0013)."""

from http import HTTPStatus

import pytest
from django.test import Client
from oscar.apps.order.models import Order

from store_backend.services import audit
from store_backend.shop.models import ConsentRecord
from store_backend.shop.models import MenuItem
from store_backend.shop.tests.conftest import Guest
from store_backend.shop.tests.test_checkout import CHECKOUT
from store_backend.shop.tests.test_checkout import fill
from store_backend.shop.tests.test_checkout import payload

pytestmark = pytest.mark.django_db

STORE = "/api/store"
ADMIN = "/api/admin"
RETURNS = "returns_withdrawal"
RETURNS_SLUG = "iade-ve-cayma-kosullari"


@pytest.fixture
def boss(owner, api_for):
    return api_for(owner, enrol=True)


@pytest.fixture
def guest(shop):
    _, variants = shop
    visitor = Guest()
    fill(visitor, variants["M"], 1)
    return visitor


def publish(boss, base="legal-pages", body="Yeni metin"):
    response = boss.post(
        f"{ADMIN}/{base}/{RETURNS}/versions",
        {"title": "Yeni başlık", "body": body},
    )
    assert response.status_code == HTTPStatus.CREATED, response.content
    return response.json()


def ok(response):
    assert response.status_code == HTTPStatus.OK, response.content
    return response.json()


# --- the new endpoints beside the old ones ----------------------------------------


@pytest.mark.parametrize(
    "path",
    ["", f"/{RETURNS_SLUG}", f"/{RETURNS_SLUG}/versions/1"],
)
def test_the_store_reads_a_static_page_as_it_read_a_legal_page(path):
    new = ok(Client().get(f"{STORE}/static-pages{path}"))

    assert new == ok(Client().get(f"{STORE}/legal-pages{path}"))


@pytest.mark.parametrize(
    "path",
    [f"/{RETURNS}/versions", f"/{RETURNS}/versions/1"],
)
def test_the_dashboard_reads_versions_under_either_name(boss, path):
    new = ok(boss.get(f"{ADMIN}/static-pages{path}"))

    assert new == ok(boss.get(f"{ADMIN}/legal-pages{path}"))


@pytest.mark.parametrize("base", ["static-pages", "legal-pages"])
def test_a_save_under_either_name_goes_live_under_both(boss, base):
    if base == "legal-pages":
        publish(boss)
    else:
        ok(boss.patch(f"{ADMIN}/static-pages/{RETURNS}", {"body": "Yeni metin"}))

    for name in ("static-pages", "legal-pages"):
        shown = ok(Client().get(f"{STORE}/{name}/{RETURNS_SLUG}"))
        assert (shown["body"], shown["version"]) == ("Yeni metin", 2)


def test_the_address_changes_under_the_new_name(boss):
    changed = ok(boss.put(f"{ADMIN}/static-pages/{RETURNS}/slug", {"slug": "iade"}))

    assert changed["slug"] == "iade"
    assert changed["redirects"] == [RETURNS_SLUG]
    assert ok(Client().get(f"{STORE}/static-pages/{RETURNS_SLUG}"))["slug"] == "iade"


def test_staff_read_the_new_dashboard_endpoints_but_only_the_owner_publishes(
    staff_user,
    api_for,
):
    staff = api_for(staff_user)

    assert staff.get(f"{ADMIN}/static-pages").status_code == HTTPStatus.OK
    published = staff.post(f"{ADMIN}/static-pages/{RETURNS}/publish")
    assert published.status_code == HTTPStatus.FORBIDDEN


def test_an_old_save_and_address_change_are_audited_under_the_new_names(boss):
    publish(boss)
    boss.put(f"{ADMIN}/static-pages/{RETURNS}/slug", {"slug": "iade"})

    published = ok(boss.get(f"{ADMIN}/audit-log?action=static_page_published"))
    moved = ok(boss.get(f"{ADMIN}/audit-log?action=static_page_slug_changed"))

    assert published["items"][0]["target_type"] == "shop.staticpageversion"
    assert moved["items"][0]["target_type"] == "static_page"


@pytest.mark.parametrize("action", ["legal_page_published", "legal_slug_changed"])
def test_an_old_audit_entry_still_shows(boss, owner, action):
    audit.record(
        owner,
        audit.Action(action),
        target=("legal_page", RETURNS),
        summary="Eski kayıt",
    )

    found = ok(boss.get(f"{ADMIN}/audit-log?action={action}"))

    assert [e["summary"] for e in found["items"]] == ["Eski kayıt"]


# --- permissions ------------------------------------------------------------------


def test_the_owner_is_told_both_permission_names(boss):
    permissions = ok(boss.get(f"{ADMIN}/me"))["permissions"]

    assert "manage_static_pages" in permissions
    assert "manage_legal_pages" in permissions


def test_staff_are_told_neither_permission_name(staff_user, api_for):
    permissions = ok(api_for(staff_user).get(f"{ADMIN}/me"))["permissions"]

    assert not {"manage_static_pages", "manage_legal_pages"} & set(permissions)


# --- settings and checkout --------------------------------------------------------


def test_the_public_settings_give_the_page_versions_under_both_names(boss):
    publish(boss)

    body = ok(Client().get(f"{STORE}/settings"))

    assert body["required_page_versions"][RETURNS] == "2"
    assert body["required_page_versions"] == body["legal_versions"]


def test_the_dashboard_settings_give_the_page_versions_under_both_names(boss):
    body = ok(boss.get(f"{ADMIN}/settings"))

    assert body["required_page_versions"][RETURNS] == "1"
    assert body["required_page_versions"] == body["legal_versions"]


@pytest.mark.parametrize(
    ("sent", "code"),
    [
        ("required_page_versions", "required_page_changed"),
        ("legal_versions", "legal_changed"),
    ],
)
def test_a_changed_page_is_refused_in_the_names_the_caller_used(
    guest,
    boss,
    sent,
    code,
):
    publish(boss)

    response = guest.post(CHECKOUT, payload(**{sent: {RETURNS: "1"}}))

    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == code
    assert response.json()["fields"] == {sent: [RETURNS]}
    assert not Order.objects.exists()


def test_the_new_name_wins_when_a_checkout_sends_both(guest, boss):
    publish(boss)

    response = guest.post(
        CHECKOUT,
        payload(
            required_page_versions={RETURNS: "2"},
            legal_versions={RETURNS: "1"},
        ),
    )

    assert response.status_code == HTTPStatus.CREATED, response.content


def test_matching_versions_under_the_new_name_are_recorded(guest, boss):
    publish(boss)

    body = guest.post(
        CHECKOUT,
        payload(required_page_versions={RETURNS: "2"}),
    ).json()

    consent = ConsentRecord.objects.get(order__number=body["number"])
    assert consent.required_page_versions[RETURNS] == "2"


# --- menus ------------------------------------------------------------------------

LEGAL_INDEX = {"target_type": "builtin", "builtin": "legal_search"}


@pytest.mark.parametrize("target_type", ["static_page", "legal_page"])
@pytest.mark.parametrize("field", ["static_page", "legal_page"])
def test_a_menu_takes_either_target_name_and_answers_with_the_old_one(
    boss,
    target_type,
    field,
):
    item = {"target_type": target_type, field: RETURNS}

    saved = ok(boss.put(f"{ADMIN}/menus/footer", {"items": [LEGAL_INDEX, item]}))

    for body in (saved, ok(boss.get(f"{ADMIN}/menus/footer"))):
        page = body["items"][1]
        assert page["target_type"] == "legal_page"
        assert page["legal_page"] == RETURNS
        assert page["static_page"] is None
        assert page["link"] == f"/{RETURNS_SLUG}"
    assert MenuItem.objects.filter(
        target_type="static_page",
        static_page=RETURNS,
    ).exists()


@pytest.mark.parametrize("target_type", ["static_page", "legal_page"])
def test_an_unknown_page_in_a_menu_is_refused_in_the_old_names(boss, target_type):
    item = {"target_type": target_type, "static_page": "nope"}

    response = boss.put(f"{ADMIN}/menus/header", {"items": [item]})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "menu_unknown_target"
    assert "items[0].legal_page" in response.json()["fields"]


def test_the_menu_picker_answers_with_the_old_target_name(boss):
    found = ok(boss.get(f"{ADMIN}/menu-targets?q=gizlilik"))

    assert [(t["target_type"], t["legal_page"], t["static_page"]) for t in found] == [
        ("legal_page", "privacy_notice", None),
    ]
