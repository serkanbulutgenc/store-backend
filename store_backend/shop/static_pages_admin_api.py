# ruff: noqa: TC003
"""Dashboard Static pages (Owner only): list, read a version, publish the next one."""

from __future__ import annotations

from datetime import datetime

from ninja import Router
from ninja import Schema

from store_backend.api.permissions import requires
from store_backend.services import static_pages
from store_backend.staff.permissions import Perm

router = Router(tags=["static pages"])


class AdminStaticPageRow(Schema):
    page: str
    slug: str
    title: str
    version: int
    created_at: datetime
    created_by: str | None = None
    # Earlier addresses of the page; each redirects to `slug`.
    redirects: list[str] = []


class AdminStaticPageVersion(AdminStaticPageRow):
    body: str


class SlugIn(Schema):
    slug: str


class PublishIn(Schema):
    title: str
    body: str


def _row(v) -> dict:
    return {
        "page": v.page,
        "slug": static_pages.slug_of(v.page),
        "title": v.title,
        "version": v.version,
        "created_at": v.created_at,
        "created_by": v.created_by.email if v.created_by else None,
    }


@router.get(
    "/static-pages",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_list",
    response=list[AdminStaticPageRow],
)
def list_pages(request):
    """The current version of every page, with the earlier addresses that redirect."""
    old = static_pages.redirects_by_page()
    return [{**_row(v), "redirects": old[v.page]} for v in static_pages.current_all()]


@router.get(
    "/static-pages/{page}/versions",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_versions",
    response=list[AdminStaticPageRow],
)
def list_versions(request, page: str):
    """Every saved version of one page, newest first, with its earlier addresses."""
    old = static_pages.redirects(page)
    return [{**_row(v), "redirects": old} for v in static_pages.versions(page)]


@router.get(
    "/static-pages/{page}/versions/{version}",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_get_version",
    response=AdminStaticPageVersion,
)
def get_version(request, page: str, version: int):
    v = static_pages.get_version(page, version)
    return {**_row(v), "body": v.body}


@router.post(
    "/static-pages/{page}/versions",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_publish",
    response={201: AdminStaticPageVersion},
)
def publish_version(request, page: str, data: PublishIn):
    """Save the next version. It is live on the Storefront at once; 422 if unchanged."""
    v = static_pages.publish(request.auth, page, title=data.title, body=data.body)
    return 201, {**_row(v), "body": v.body}


@router.put(
    "/static-pages/{page}/slug",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_change_slug",
    response=AdminStaticPageRow,
)
def change_slug(request, page: str, payload: SlugIn):
    """Give a page a new address. The old one keeps redirecting to it; the page's
    versions and the Consent records that point at them do not move."""
    static_pages.change_slug(request.user, page, payload.slug)
    current = static_pages.current(page)
    return {**_row(current), "redirects": static_pages.redirects(page)}
