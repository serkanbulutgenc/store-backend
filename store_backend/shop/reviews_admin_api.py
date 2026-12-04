# ruff: noqa: TC003
"""Dashboard review moderation: Owner and Staff (a correctable action, ADR 0001)."""

from __future__ import annotations

from datetime import datetime
from http import HTTPStatus
from typing import Literal

from ninja import Field
from ninja import Router
from ninja import Schema
from ninja.pagination import paginate
from pydantic import field_validator

from store_backend.api.pagination import PageOffsetPagination
from store_backend.api.permissions import requires
from store_backend.services import bulk
from store_backend.services import reviews
from store_backend.shop.models import ReviewStatus
from store_backend.staff.permissions import Perm

router = Router(tags=["reviews"])


class AdminReviewOut(Schema):
    id: int
    product_id: int
    product_title: str
    author: str
    author_email: str
    stars: int
    body: str
    status: str
    created_at: datetime
    updated_at: datetime
    moderated_by: str | None
    moderated_at: datetime | None

    @staticmethod
    def resolve_product_title(obj) -> str:
        return obj.product.title

    @staticmethod
    def resolve_author(obj) -> str:
        return reviews.display_name(obj.user)

    @staticmethod
    def resolve_author_email(obj) -> str:
        return obj.user.email

    @staticmethod
    def resolve_moderated_by(obj) -> str | None:
        return obj.moderated_by.email if obj.moderated_by else None


@router.get(
    "/reviews",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="reviews_admin_list",
    response=list[AdminReviewOut],
)
@paginate(PageOffsetPagination)
def list_reviews(request, status: str | None = None):
    """Reviews with text, by `status` (pending, published or rejected). Pending ones
    come oldest first."""
    return reviews.queue(status)


class BulkReviewStatusIn(Schema):
    ids: list[int] = Field(min_length=1, max_length=bulk.MAX_ITEMS)
    status: Literal["published", "rejected"]

    @field_validator("ids")
    @classmethod
    def distinct(cls, ids):
        if len(set(ids)) != len(ids):
            msg = "Aynı yorum bir işlemde iki kez gönderilemez."
            raise ValueError(msg)
        return ids


class BulkReviewResult(Schema):
    id: int
    outcome: bulk.Outcome
    code: str | None = None
    message: str | None = None


# Before `/reviews/{review_id}/...`, which would otherwise take "bulk" for an id.
@router.post(
    "/reviews/bulk/status",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="reviews_admin_bulk_set_status",
    response=list[BulkReviewResult],
)
def bulk_set_review_status(request, data: BulkReviewStatusIn):
    """Approve (`published`) or reject. One result per Review; one already there is
    skipped."""
    target = ReviewStatus(data.status)

    def decide(pk: int):
        if not reviews.decide_in_bulk(request.auth, pk, target):
            return bulk.SKIPPED
        return None

    return [
        {"id": pk, "outcome": outcome, "code": code, "message": message}
        for pk, outcome, code, message in bulk.apply(data.ids, decide)
    ]


@router.post(
    "/reviews/{review_id}/approve",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="reviews_admin_approve",
    response=AdminReviewOut,
)
def approve_review(request, review_id: int):
    return reviews.approve(request.auth, review_id)


@router.post(
    "/reviews/{review_id}/reject",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="reviews_admin_reject",
    response=AdminReviewOut,
)
def reject_review(request, review_id: int):
    return reviews.reject(request.auth, review_id)


@router.delete(
    "/reviews/{review_id}",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="reviews_admin_delete",
    response={HTTPStatus.NO_CONTENT: None},
)
def delete_review(request, review_id: int):
    reviews.delete(request.auth, review_id)
    return HTTPStatus.NO_CONTENT, None
