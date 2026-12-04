"""The request and result of one batch status move on content under the approval rule
(ADR 0015): Collections, Banners, Campaign pages and Static pages."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ninja import Schema
from pydantic import Field
from pydantic import field_validator

from store_backend.services import bulk

if TYPE_CHECKING:
    from collections.abc import Callable


def _distinct(ids: list) -> list:
    if len(set(ids)) != len(ids):
        msg = "Aynı kayıt bir işlemde iki kez gönderilemez."
        raise ValueError(msg)
    return ids


class BulkContentIn(Schema):
    ids: list[int] = Field(min_length=1, max_length=bulk.MAX_ITEMS)

    _distinct = field_validator("ids")(_distinct)


class BulkContentResult(Schema):
    id: int
    outcome: bulk.Outcome
    code: str | None = None
    message: str | None = None


class BulkStaticPageIn(Schema):
    ids: list[str] = Field(min_length=1, max_length=bulk.MAX_ITEMS)  # page keys

    _distinct = field_validator("ids")(_distinct)


class BulkStaticPageResult(Schema):
    id: str
    outcome: bulk.Outcome
    code: str | None = None
    message: str | None = None


def run[T](ids: list[T], action: Callable[[T], object]) -> list[dict]:
    return [
        {"id": item, "outcome": outcome, "code": code, "message": message}
        for item, outcome, code, message in bulk.apply(ids, action)
    ]
