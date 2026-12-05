"""Contact status and assignee: audited, and settable in bulk (ADR 0015)."""

from http import HTTPStatus

import pytest
from django.contrib.auth.models import Permission

from store_backend.shop.models import ContactCategory
from store_backend.shop.models import ContactThread
from store_backend.staff.models import AuditEntry
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

THREADS = "/api/admin/contact-threads"
STATUS = f"{THREADS}/bulk/status"
ASSIGN = f"{THREADS}/bulk/assign-to-me"


@pytest.fixture
def me(staff_user):
    return staff_user


@pytest.fixture
def staff(me, api_for):
    return api_for(me)


def make(**fields):
    return ContactThread.objects.create(
        category=ContactCategory.objects.get(name="Order question"),
        name="Ayşe Yılmaz",
        email="ayse@example.com",
        **fields,
    )


def changes(thread):
    entries = AuditEntry.objects.filter(
        target_type="shop.contactthread",
        target_id=str(thread.pk),
    ).order_by("id")
    return [(e.action, e.before, e.after) for e in entries]


def status_change(before, after):
    return ("contact_status_changed", {"status": before}, {"status": after})


def assignee_change(before, after):
    return (
        "contact_assignee_changed",
        {"assignee_id": before and before.pk},
        {"assignee_id": after and after.pk},
    )


def results(response):
    assert response.status_code == HTTPStatus.OK, response.content
    return {r["id"]: (r["outcome"], r["code"]) for r in response.json()}


def test_the_thread_page_logs_status_and_assignee_separately(staff, me):
    thread = make()
    url = f"{THREADS}/{thread.pk}"

    staff.patch(url, {"status": "answered", "assignee_id": me.pk})
    staff.patch(url, {"assignee_id": None})

    assert changes(thread) == [
        status_change("new", "answered"),
        assignee_change(None, me),
        assignee_change(me, None),
    ]
    entry = AuditEntry.objects.filter(target_type="shop.contactthread").first()
    assert entry.actor_id == me.pk
    assert "ayse" not in entry.summary.lower()
    assert "Ayşe" not in entry.summary


def test_a_change_that_changes_nothing_is_not_logged(staff, me):
    thread = make(assignee=me)
    unassigned = make()

    for url, data in [
        (f"{THREADS}/{thread.pk}", {"status": "new"}),
        (f"{THREADS}/{thread.pk}", {"assignee_id": me.pk}),
        (f"{THREADS}/{unassigned.pk}", {"assignee_id": None}),
    ]:
        assert staff.patch(url, data).status_code == HTTPStatus.OK

    assert changes(thread) == []
    assert changes(unassigned) == []


def test_a_batch_sets_the_status_and_skips_those_already_there(staff):
    fresh = make()
    done = make(status="answered")

    response = staff.post(
        STATUS,
        {"ids": [999999, fresh.pk, done.pk], "status": "answered"},
    )

    assert results(response) == {
        999999: ("failed", "not_found"),
        fresh.pk: ("ok", None),
        done.pk: ("skipped", None),
    }
    assert response.json()[0]["message"]
    fresh.refresh_from_db()
    assert fresh.status == "answered"
    assert changes(fresh) == [status_change("new", "answered")]
    assert changes(done) == []


def test_a_batch_assigns_to_me_taking_over_from_others(staff, me):
    other = staff_member("Staff")
    free = make()
    theirs = make(assignee=other)
    mine = make(assignee=me)

    response = staff.post(ASSIGN, {"ids": [free.pk, theirs.pk, mine.pk, 999999]})

    assert results(response) == {
        free.pk: ("ok", None),
        theirs.pk: ("ok", None),
        mine.pk: ("skipped", None),
        999999: ("failed", "not_found"),
    }
    theirs.refresh_from_db()
    assert theirs.assignee == me
    assert changes(free) == [assignee_change(None, me)]
    assert changes(theirs) == [assignee_change(other, me)]
    assert changes(mine) == []


@pytest.mark.parametrize(
    ("url", "data"),
    [
        (STATUS, {"ids": [1], "status": "bogus"}),
        (STATUS, {"ids": [], "status": "new"}),
        (STATUS, {"ids": list(range(101)), "status": "new"}),
        (STATUS, {"ids": [1, 1], "status": "new"}),
        (ASSIGN, {"ids": []}),
        (ASSIGN, {"ids": list(range(101))}),
        (ASSIGN, {"ids": [1, 1]}),
    ],
)
def test_a_batch_takes_up_to_a_page_of_different_threads(staff, url, data):
    response = staff.post(url, data)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content


@pytest.mark.parametrize(
    ("url", "data"),
    [(STATUS, {"status": "answered"}), (ASSIGN, {})],
)
def test_a_batch_needs_the_single_actions_permission(api_for, url, data):
    user = staff_member("Staff")
    permission = Permission.objects.get(codename="edit_contact")
    for group in user.groups.all():
        group.permissions.remove(permission)
    thread = make()

    response = api_for(user).post(url, {"ids": [thread.pk], **data})

    assert response.status_code == HTTPStatus.FORBIDDEN, response.content
    assert changes(thread) == []
