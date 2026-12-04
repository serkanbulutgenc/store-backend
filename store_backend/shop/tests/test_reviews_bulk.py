"""Approve and reject Reviews in bulk (ADR 0015); a repeat changes and logs nothing."""

from http import HTTPStatus

import pytest
from django.contrib.auth.models import Permission

from store_backend.conftest import make_verified_user
from store_backend.shop.models import Review
from store_backend.shop.models import ReviewStatus
from store_backend.staff.models import AuditEntry
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

ADMIN = "/api/admin/reviews"
BULK = f"{ADMIN}/bulk/status"


@pytest.fixture
def staff(staff_user, api_for):
    return api_for(staff_user)


@pytest.fixture
def make(shop):
    def _make(status=ReviewStatus.PENDING):
        return Review.objects.create(
            user=make_verified_user(),
            product=shop[0],
            stars=4,
            body="Güzel.",
            status=status,
        )

    return _make


def changes(review):
    entries = AuditEntry.objects.filter(
        target_type="shop.review",
        target_id=str(review.pk),
    ).order_by("id")
    return [(e.action, e.before["status"], e.after["status"]) for e in entries]


def results(response):
    assert response.status_code == HTTPStatus.OK, response.content
    return {r["id"]: (r["outcome"], r["code"]) for r in response.json()}


def test_a_batch_approves_what_it_can_and_skips_the_rest(staff, make):
    waiting = make()
    rejected = make(ReviewStatus.REJECTED)
    live = make(ReviewStatus.PUBLISHED)

    response = staff.post(
        BULK,
        {"ids": [999999, waiting.pk, rejected.pk, live.pk], "status": "published"},
    )

    assert results(response) == {
        999999: ("failed", "not_found"),
        waiting.pk: ("ok", None),
        rejected.pk: ("ok", None),
        live.pk: ("skipped", None),
    }
    assert response.json()[0]["message"]
    waiting.refresh_from_db()
    assert waiting.status == "published"
    assert changes(waiting) == [("review_approved", "pending", "published")]
    assert changes(rejected) == [("review_approved", "rejected", "published")]
    assert changes(live) == []
    live.refresh_from_db()
    assert live.moderated_at is None


def test_a_batch_rejects_published_reviews(staff, make):
    live = make(ReviewStatus.PUBLISHED)
    gone = make(ReviewStatus.REJECTED)

    response = staff.post(BULK, {"ids": [live.pk, gone.pk], "status": "rejected"})

    assert results(response) == {live.pk: ("ok", None), gone.pk: ("skipped", None)}
    assert changes(live) == [("review_rejected", "published", "rejected")]
    assert changes(gone) == []


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_repeated_single_action_logs_once(staff, make, action):
    review = make()

    for _ in range(2):
        response = staff.post(f"{ADMIN}/{review.pk}/{action}")
        assert response.status_code == HTTPStatus.OK

    assert len(changes(review)) == 1


@pytest.mark.parametrize(
    "data",
    [
        {"ids": [1], "status": "pending"},
        {"ids": [], "status": "published"},
        {"ids": list(range(101)), "status": "published"},
        {"ids": [1, 1], "status": "published"},
    ],
    ids=["pending", "none", "too-many", "twice"],
)
def test_a_batch_is_an_approval_or_rejection_of_different_reviews(staff, data):
    response = staff.post(BULK, data)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content


def test_a_batch_needs_the_single_actions_permission(api_for, make):
    user = staff_member("Staff")
    permission = Permission.objects.get(codename="manage_products")
    for group in user.groups.all():
        group.permissions.remove(permission)
    review = make()

    response = api_for(user).post(BULK, {"ids": [review.pk], "status": "published"})

    assert response.status_code == HTTPStatus.FORBIDDEN, response.content
    assert changes(review) == []
