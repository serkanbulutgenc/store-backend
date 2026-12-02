"""Static pages under the Approval rule: Staff draft and submit, the Owner decides
(#213, ADR 0013)."""

from http import HTTPStatus

import pytest
from django.test import Client

from store_backend.shop.models import StaticPage
from store_backend.staff.tests.conftest import api_for  # noqa: F401
from store_backend.staff.tests.conftest import owner  # noqa: F401
from store_backend.staff.tests.conftest import staff_member
from store_backend.staff.tests.conftest import staff_user  # noqa: F401

pytestmark = pytest.mark.django_db

ADMIN = "/api/admin/static-pages"
STORE = "/api/store/static-pages"
QUEUE = "/api/admin/approvals"
RETURNS = "returns_withdrawal"


@pytest.fixture
def boss(owner, api_for):  # noqa: F811
    return api_for(owner, enrol=True)


@pytest.fixture
def staff(staff_user, api_for):  # noqa: F811
    return api_for(staff_user)


def ok(response, status=HTTPStatus.OK):
    assert response.status_code == status, response.content
    return response.json()


def create(client, title="Beden Rehberi", **values):
    data = {"title": title, "body": "Ölçüler", **values}
    return ok(client.post(ADMIN, data), HTTPStatus.CREATED)


# --- drafting ---------------------------------------------------------------------


def test_staff_draft_and_edit_a_page_but_cannot_publish_unpublish_or_delete_it(
    staff,
    boss,
):
    page = create(staff)
    key = page["page"]

    assert (page["status"], page["slug"]) == ("draft", "beden-rehberi")
    edited = ok(staff.patch(f"{ADMIN}/{key}", {"body": "Yeni ölçüler"}))
    assert edited["body"] == "Yeni ölçüler"
    assert ok(staff.get(f"{ADMIN}/{key}"))["page"] == key
    assert key in [row["page"] for row in ok(staff.get(ADMIN))]

    for call in (
        staff.post(f"{ADMIN}/{key}/publish"),
        staff.post(f"{ADMIN}/{key}/unpublish"),
        staff.delete(f"{ADMIN}/{key}"),
    ):
        assert call.status_code == HTTPStatus.FORBIDDEN
    assert ok(boss.get(f"{ADMIN}/{key}"))["status"] == "draft"


def test_staff_read_a_required_page_and_its_history_but_cannot_change_it(staff, boss):
    page = ok(staff.get(f"{ADMIN}/{RETURNS}"))
    assert (page["is_required"], page["status"]) == (True, "published")
    assert ok(staff.get(f"{ADMIN}/{RETURNS}/versions"))
    assert ok(staff.get(f"{ADMIN}/{RETURNS}/versions/1"))["body"]

    refused = [
        staff.patch(f"{ADMIN}/{RETURNS}", {"body": "Başka metin"}),
        staff.put(f"{ADMIN}/{RETURNS}/slug", {"slug": "baska-adres"}),
        staff.post(f"{ADMIN}/{RETURNS}/submit"),
        staff.post(f"{ADMIN}/{RETURNS}/withdraw"),
    ]
    assert [r.status_code for r in refused] == [HTTPStatus.FORBIDDEN] * 4
    after = ok(boss.get(f"{ADMIN}/{RETURNS}"))
    assert after == page
    assert not ok(boss.get("/api/admin/approvals"))["items"]


# --- submitting and deciding ------------------------------------------------------


def seen_by_shoppers(slug):
    return Client().get(f"{STORE}/{slug}").status_code


def test_a_submitted_draft_waits_in_the_queue_until_the_owner_approves_it(
    staff,
    boss,
):
    page = create(staff)
    key = page["page"]

    submitted = ok(staff.post(f"{ADMIN}/{key}/submit"))

    assert submitted["status"] == "pending_approval"
    assert seen_by_shoppers(page["slug"]) == HTTPStatus.NOT_FOUND
    queue = ok(boss.get(QUEUE))
    assert queue["count"] == 1
    assert [(i["type"], i["id"]) for i in queue["items"]] == [
        ("static_page", staff_page_id(key)),
    ]

    ok(boss.post(f"{QUEUE}/static_page/{staff_page_id(key)}/approve"))

    assert ok(boss.get(f"{ADMIN}/{key}"))["status"] == "published"
    assert seen_by_shoppers(page["slug"]) == HTTPStatus.OK
    assert ok(boss.get(QUEUE))["count"] == 0


def staff_page_id(key):
    return StaticPage.objects.get(key=key).pk


def test_the_owner_rejects_with_a_reason_and_staff_can_read_it(staff, boss):
    page = create(staff)
    key = page["page"]
    ok(staff.post(f"{ADMIN}/{key}/submit"))

    ok(
        boss.post(
            f"{QUEUE}/static_page/{staff_page_id(key)}/reject",
            {"reason": "Eksik"},
        ),
    )

    back = ok(staff.get(f"{ADMIN}/{key}"))
    assert back["status"] == "draft"
    assert back["rejection_reason"] == "Eksik"
    assert ok(boss.get(QUEUE))["count"] == 0


def test_staff_withdraw_their_submission_but_not_a_colleagues(staff, api_for):  # noqa: F811
    page = create(staff)
    key = page["page"]
    ok(staff.post(f"{ADMIN}/{key}/submit"))
    colleague = api_for(staff_member("Staff", email="baska@example.com"))

    assert colleague.post(f"{ADMIN}/{key}/withdraw").status_code in (
        HTTPStatus.FORBIDDEN,
        HTTPStatus.CONFLICT,
    )
    assert ok(staff.post(f"{ADMIN}/{key}/withdraw"))["status"] == "draft"


def test_a_staff_edit_of_a_published_page_waits_as_one_pending_change(staff, boss):
    page = create(boss)
    key = page["page"]
    ok(boss.post(f"{ADMIN}/{key}/publish"))

    first = ok(staff.patch(f"{ADMIN}/{key}", {"body": "Staff metni"}))
    second = ok(staff.patch(f"{ADMIN}/{key}", {"title": "Yeni başlık"}))

    assert first["has_pending_change"] is True
    assert first["body"] == "Ölçüler"  # the live text is unchanged
    assert second["title"] == "Beden Rehberi"
    assert second["pending_change"]["title"] == "Yeni başlık"
    assert second["pending_change"]["body"] == "Staff metni"  # amended, not replaced
    shown = ok(Client().get(f"{STORE}/{page['slug']}"))
    assert (shown["title"], shown["body"], shown["version"]) == (
        "Beden Rehberi",
        "Ölçüler",
        1,
    )
    queue = ok(boss.get(QUEUE))
    assert [(i["type"], i["id"]) for i in queue["items"]] == [
        ("static_page", staff_page_id(key)),
    ]

    ok(boss.post(f"{QUEUE}/static_page/{staff_page_id(key)}/approve"))

    shown = ok(Client().get(f"{STORE}/{page['slug']}"))
    assert (shown["title"], shown["body"], shown["version"]) == (
        "Yeni başlık",
        "Staff metni",
        2,
    )
    assert ok(boss.get(f"{ADMIN}/{key}"))["has_pending_change"] is False


# --- the address ------------------------------------------------------------------


def test_staff_set_the_address_only_until_the_first_publish(staff, boss):
    page = create(staff)
    key = page["page"]

    moved = ok(staff.put(f"{ADMIN}/{key}/slug", {"slug": "olcu-tablosu"}))
    assert moved["slug"] == "olcu-tablosu"
    assert ok(staff.put(f"{ADMIN}/{key}/slug", {"slug": ""}))["slug"] == "beden-rehberi"

    ok(boss.post(f"{ADMIN}/{key}/publish"))
    refused = staff.put(f"{ADMIN}/{key}/slug", {"slug": "baska-adres"})
    assert refused.status_code == HTTPStatus.FORBIDDEN
    ok(boss.post(f"{ADMIN}/{key}/unpublish"))
    refused = staff.put(f"{ADMIN}/{key}/slug", {"slug": "baska-adres"})
    assert refused.status_code == HTTPStatus.FORBIDDEN  # published once is enough
    assert ok(boss.get(f"{ADMIN}/{key}"))["slug"] == "beden-rehberi"


def test_the_owner_changes_the_address_while_a_staff_change_waits(staff, boss):
    page = create(boss)
    key = page["page"]
    ok(boss.post(f"{ADMIN}/{key}/publish"))
    ok(staff.patch(f"{ADMIN}/{key}", {"body": "Staff metni"}))

    moved = ok(boss.put(f"{ADMIN}/{key}/slug", {"slug": "olcu-tablosu"}))

    assert moved["slug"] == "olcu-tablosu"
    assert moved["pending_change"]["body"] == "Staff metni"
    assert (
        Client().get(f"{STORE}/beden-rehberi").status_code == HTTPStatus.OK
    )  # redirect


def test_a_draft_without_text_cannot_be_submitted(staff, boss):
    page = create(staff, body="")

    refused = staff.post(f"{ADMIN}/{page['page']}/submit")

    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert ok(staff.get(f"{ADMIN}/{page['page']}"))["status"] == "draft"
    assert ok(boss.get(QUEUE))["count"] == 0
