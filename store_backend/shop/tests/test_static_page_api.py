"""The Static page API names, and that the old Legal page ones are gone (ADR 0013)."""

from http import HTTPStatus

import pytest
from django.test import Client
from oscar.apps.order.models import Order

from store_backend.api.errors import UnprocessableError
from store_backend.services import audit
from store_backend.services import static_pages
from store_backend.shop.models import ConsentRecord
from store_backend.shop.models import MenuItem
from store_backend.shop.models import StaticPage
from store_backend.shop.tests.conftest import Guest
from store_backend.shop.tests.test_checkout import CHECKOUT
from store_backend.shop.tests.test_checkout import fill
from store_backend.shop.tests.test_checkout import payload
from store_backend.staff.models import ApprovalStatus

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


def publish(boss, body="Yeni metin"):
    """The Owner's save of a live page goes live at once, as the next version."""
    return ok(
        boss.patch(
            f"{ADMIN}/static-pages/{RETURNS}",
            {"title": "Yeni başlık", "body": body},
        ),
    )


def ok(response):
    assert response.status_code == HTTPStatus.OK, response.content
    return response.json()


# --- the endpoints --------------------------------------------------------------


@pytest.mark.parametrize("base", [STORE, ADMIN])
def test_the_old_legal_page_endpoints_are_gone(boss, base):
    assert boss.get(f"{base}/legal-pages").status_code == HTTPStatus.NOT_FOUND
    assert boss.get(f"{base}/legal-pages/search").status_code == HTTPStatus.NOT_FOUND


def test_a_save_goes_live_on_the_storefront(boss):
    publish(boss)

    shown = ok(Client().get(f"{STORE}/static-pages/{RETURNS_SLUG}"))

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


def test_an_address_change_is_audited_under_the_new_name(boss):
    boss.put(f"{ADMIN}/static-pages/{RETURNS}/slug", {"slug": "iade"})

    moved = ok(boss.get(f"{ADMIN}/audit-log?action=static_page_slug_changed"))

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


def test_the_owner_is_told_the_permission_by_its_one_name(boss):
    permissions = ok(boss.get(f"{ADMIN}/me"))["permissions"]

    assert "manage_static_pages" in permissions
    assert "manage_legal_pages" not in permissions


def test_staff_may_edit_pages_but_are_not_told_they_manage_them(staff_user, api_for):
    permissions = ok(api_for(staff_user).get(f"{ADMIN}/me"))["permissions"]

    assert "edit_static_pages" in permissions
    assert "manage_static_pages" not in permissions


# --- settings and checkout --------------------------------------------------------


def test_the_public_settings_give_the_page_versions_under_the_new_name_only(boss):
    publish(boss)

    body = ok(Client().get(f"{STORE}/settings"))

    assert body["required_page_versions"][RETURNS] == "2"
    assert "legal_versions" not in body


def test_the_dashboard_settings_give_the_page_versions_under_the_new_name_only(boss):
    body = ok(boss.get(f"{ADMIN}/settings"))

    assert body["required_page_versions"][RETURNS] == "1"
    assert "legal_versions" not in body


def test_a_changed_page_is_refused_so_the_shopper_reconfirms(guest, boss):
    publish(boss)

    response = guest.post(
        CHECKOUT,
        payload(required_page_versions={RETURNS: "1"}),
    )

    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "required_page_changed"
    assert response.json()["fields"] == {"required_page_versions": [RETURNS]}
    assert not Order.objects.exists()


def test_the_old_checkout_name_is_ignored(guest, boss):
    publish(boss)

    response = guest.post(CHECKOUT, payload(legal_versions={RETURNS: "1"}))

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

HOME = {"target_type": "builtin", "builtin": "home"}


def test_a_menu_names_a_page_target_static_page(boss):
    item = {"target_type": "static_page", "static_page": RETURNS}

    saved = ok(boss.put(f"{ADMIN}/menus/footer", {"items": [HOME, item]}))

    for body in (saved, ok(boss.get(f"{ADMIN}/menus/footer"))):
        page = body["items"][1]
        assert page["target_type"] == "static_page"
        assert page["static_page"] == RETURNS
        assert "legal_page" not in page
        assert page["link"] == f"/{RETURNS_SLUG}"
    assert MenuItem.objects.filter(
        target_type="static_page",
        static_page=RETURNS,
    ).exists()


def test_the_old_target_name_is_refused(boss):
    item = {"target_type": "legal_page", "legal_page": RETURNS}

    before = MenuItem.objects.count()

    response = boss.put(f"{ADMIN}/menus/footer", {"items": [HOME, item]})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert MenuItem.objects.count() == before


def test_an_unknown_page_in_a_menu_is_refused(boss):
    item = {"target_type": "static_page", "static_page": "nope"}

    response = boss.put(f"{ADMIN}/menus/header", {"items": [item]})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "menu_unknown_target"
    assert "items[0].static_page" in response.json()["fields"]


def test_the_menu_picker_answers_with_the_new_target_name(boss):
    found = ok(boss.get(f"{ADMIN}/menu-targets?q=gizlilik"))

    assert [(t["target_type"], t["static_page"]) for t in found] == [
        ("static_page", "privacy_notice"),
    ]


# --- Content blocks (ADR 0014) --------------------------------------------------

BLOCKS = [
    ":::collapsible[Soru]\nYanıt.\n:::",
    ':::callout{type="warning"}\nDikkat.\n:::',
    "Metin\n\n::button[Git]{href=/}",
    "> :::collapsible[Soru]\n> Yanıt.\n> :::",
    "- :::callout{type=info}\n  Bilgi.\n  :::",
    "1. ::::tabs\n   ::::",
    "::::bilinmeyen\nMetin.\n::::",
    "\ufeff:::collapsible[Soru]\nYanıt.\n:::",  # an invisible byte-order mark
]


@pytest.mark.parametrize("body", BLOCKS)
def test_a_required_page_refuses_a_content_block(boss, body):
    before = ok(boss.get(f"{ADMIN}/static-pages/{RETURNS}"))

    response = boss.patch(f"{ADMIN}/static-pages/{RETURNS}", {"body": body})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content
    assert "body" in response.json()["fields"]
    assert ok(boss.get(f"{ADMIN}/static-pages/{RETURNS}")) == before


def test_publish_required_refuses_a_content_block(owner):
    with pytest.raises(UnprocessableError) as refused:
        static_pages.publish_required(
            owner,
            RETURNS,
            title="Başlık",
            body=BLOCKS[0],
        )

    assert "body" in refused.value.fields


def test_publishing_a_required_page_refuses_a_block_it_already_holds(owner):
    StaticPage.objects.filter(key=RETURNS).update(
        status=ApprovalStatus.UNPUBLISHED,
        body=BLOCKS[0],
    )

    with pytest.raises(UnprocessableError):
        static_pages.publish_page(owner, RETURNS)


def test_a_colon_in_running_text_is_not_a_block(boss):
    body = "Saat 09:00. Not:abc\n\nE-posta:info@example.com ::: ve a::b\n: tek"

    assert publish(boss, body)["body"] == body


def test_other_pages_may_hold_content_blocks(boss):
    made = boss.post(f"{ADMIN}/static-pages", {"title": "SSS", "body": BLOCKS[0]})

    assert made.status_code == HTTPStatus.CREATED, made.content


def test_a_required_page_may_hold_an_image(boss):
    body = "Metin\n\n![Depo](/media/description/depo.webp)"

    assert publish(boss, body)["body"] == body
