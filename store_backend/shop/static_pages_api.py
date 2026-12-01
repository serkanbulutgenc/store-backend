# ruff: noqa: TC003
"""Public Static pages: read the current text or an older version."""

from __future__ import annotations

from datetime import datetime

from ninja import Router
from ninja import Schema

from store_backend.services import static_pages

router = Router(tags=["static pages"])


class StaticPageRow(Schema):
    page: str
    slug: str
    title: str
    version: int


class StaticPageOut(StaticPageRow):
    body: str
    created_at: datetime


def row(v) -> dict:
    return {
        "page": v.page,
        "slug": static_pages.slug_of(v.page),
        "title": v.title,
        "version": v.version,
    }


def _full(v) -> dict:
    return {**row(v), "body": v.body, "created_at": v.created_at}


@router.get(
    "/static-pages",
    auth=None,
    operation_id="static_pages_list_public",
    response=list[StaticPageRow],
)
def list_pages(request):
    """The current version of every published Static page."""
    return [row(v) for v in static_pages.published_versions()]


@router.get(
    "/static-pages/{slug}",
    auth=None,
    operation_id="static_pages_get_public",
    response=StaticPageOut,
)
def get_page(request, slug: str):
    return _full(static_pages.current(static_pages.page_for_slug(slug)))


@router.get(
    "/static-pages/{slug}/versions/{version}",
    auth=None,
    operation_id="static_pages_get_public_version",
    response=StaticPageOut,
)
def get_page_version(request, slug: str, version: int):
    """An older text, so a Consent record can show what a Shopper accepted."""
    page = static_pages.page_for_slug(slug)
    return _full(static_pages.get_version(page, version))
