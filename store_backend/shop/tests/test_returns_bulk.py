# ruff: noqa: F811
"""Bulk approve of return requests (ADR 0015): one result per request."""

from http import HTTPStatus

import pytest
from django.contrib.auth.models import Permission

from store_backend.services import audit
from store_backend.shop.models import ReturnStatus
from store_backend.shop.tests.conftest import shop  # noqa: F401
from store_backend.shop.tests.test_return_review import audited
from store_backend.shop.tests.test_return_review import delivered  # noqa: F401
from store_backend.shop.tests.test_return_review import filed
from store_backend.shop.tests.test_return_review import mails
from store_backend.shop.tests.test_return_review import review
from store_backend.shop.tests.test_return_review import staff  # noqa: F401
from store_backend.staff.tests.conftest import api_for  # noqa: F401
from store_backend.staff.tests.conftest import owner  # noqa: F401
from store_backend.staff.tests.conftest import staff_user  # noqa: F401

pytestmark = pytest.mark.django_db

RETURNS = "/api/admin/returns"
BULK_APPROVE = f"{RETURNS}/bulk/approve"


@pytest.fixture
def two(delivered):
    return [filed(delivered), filed(delivered)]


def status(request):
    request.refresh_from_db()
    return request.status


def test_a_request_in_the_wrong_state_fails_and_the_others_are_approved(
    delivered,
    two,
    staff,
):
    waiting, decided = two
    review(staff, delivered, decided.pk, "reject", {"reason": "Kullanılmış ürün"})

    response = staff.post(BULK_APPROVE, {"ids": [decided.pk, waiting.pk, 999999]})

    assert response.status_code == HTTPStatus.OK, response.content
    assert [(r["id"], r["outcome"], r["code"]) for r in response.json()] == [
        (decided.pk, "failed", "illegal_transition"),
        (waiting.pk, "ok", None),
        (999999, "failed", "not_found"),
    ]
    assert response.json()[0]["message"]
    assert status(waiting) == ReturnStatus.APPROVED
    assert status(decided) == ReturnStatus.REJECTED
    (entry,) = audited(audit.Action.RETURN_APPROVED, delivered)
    assert entry.after["return_request"] == waiting.pk


def test_only_an_approved_request_gets_an_email(
    delivered,
    two,
    staff,
    django_capture_on_commit_callbacks,
):
    waiting, decided = two
    review(staff, delivered, decided.pk, "approve")
    before = len(mails("return_approved"))

    with django_capture_on_commit_callbacks(execute=True):
        staff.post(BULK_APPROVE, {"ids": [waiting.pk, decided.pk]})

    assert len(mails("return_approved")) == before + 1


@pytest.mark.parametrize(
    "ids",
    [[], list(range(1, 102)), [1, 1]],
    ids=["none", "too-many", "twice"],
)
def test_a_batch_is_one_to_a_hundred_different_requests(staff, ids):
    response = staff.post(BULK_APPROVE, {"ids": ids})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content


def test_the_batch_needs_the_single_actions_permission(
    delivered,
    staff_user,
    api_for,
):
    request = filed(delivered)
    permission = Permission.objects.get(codename="manage_orders")
    for group in staff_user.groups.all():
        group.permissions.remove(permission)

    response = api_for(staff_user).post(BULK_APPROVE, {"ids": [request.pk]})

    assert response.status_code == HTTPStatus.FORBIDDEN, response.content
    assert status(request) == ReturnStatus.REQUESTED


@pytest.mark.parametrize(
    ("steps", "actions"),
    [
        ([], ["approve", "reject"]),
        (["approve"], ["receive"]),
        (["reject"], []),
    ],
    ids=["requested", "approved", "rejected"],
)
def test_each_list_row_names_its_legal_actions(delivered, staff, steps, actions):
    request = filed(delivered)
    for step in steps:
        review(staff, delivered, request.pk, step, {"reason": "Kullanılmış ürün"})

    (row,) = staff.get(RETURNS).json()["items"]

    assert row["actions"] == actions
