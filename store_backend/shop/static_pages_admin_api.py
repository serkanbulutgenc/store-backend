# ruff: noqa: TC003
"""Dashboard Static pages (Owner only): list, read a version, publish the next one."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from ninja import Router
from ninja import Schema

from store_backend.api import content_bulk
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


class AdminPendingChange(Schema):
    """A Staff edit of a published page, waiting for the Owner."""

    title: str
    body: str
    submitted_by: str | None
    updated_at: datetime


class AdminStaticPageSummary(Schema):
    page: str
    slug: str
    title: str
    status: Literal["draft", "pending_approval", "published", "unpublished"]
    is_required: bool
    # The newest text that went live; null for a page that never did.
    version: int | None
    has_pending_change: bool
    published_at: datetime | None
    updated_at: datetime


class AdminStaticPage(AdminStaticPageSummary):
    body: str
    # Earlier addresses of the page; each redirects to `slug`.
    redirects: list[str]
    # Why the Owner sent a draft back; empty otherwise.
    rejection_reason: str
    pending_change: AdminPendingChange | None


class StaticPageIn(Schema):
    title: str
    body: str = ""
    slug: str = ""  # empty: made from the title


class StaticPagePatch(Schema):
    title: str | None = None  # null means "leave it"
    body: str | None = None


class SlugIn(Schema):
    slug: str


class PublishIn(Schema):
    title: str
    body: str


def version_row(v) -> dict:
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
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_list",
    response=list[AdminStaticPageSummary],
)
def list_pages(request):
    """Every page: the Required ones in their fixed order, then the others by title."""
    return static_pages.listing()


@router.post(
    "/static-pages",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_create",
    response={201: AdminStaticPage},
)
def create_page(request, data: StaticPageIn):
    """A new draft. Without `slug` its address is made from the title."""
    page = static_pages.create(request.auth, **data.model_dump())
    return 201, static_pages.view(page.key)


# Before the `{id}` routes, which would otherwise take "bulk" for one.
@router.post(
    "/static-pages/bulk/submit",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_bulk_submit",
    response=list[content_bulk.BulkStaticPageResult],
)
def bulk_submit_static_pages(request, data: content_bulk.BulkStaticPageIn):
    """Drafts to pending approval. One result per item."""
    return content_bulk.run(
        data.ids,
        lambda key: static_pages.submit(request.auth, key),
    )


@router.post(
    "/static-pages/bulk/withdraw",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_bulk_withdraw",
    response=list[content_bulk.BulkStaticPageResult],
)
def bulk_withdraw_static_pages(request, data: content_bulk.BulkStaticPageIn):
    """Back to draft; only what the caller submitted. One result per item."""
    return content_bulk.run(
        data.ids,
        lambda key: static_pages.withdraw(request.auth, key),
    )


@router.post(
    "/static-pages/bulk/publish",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_bulk_publish",
    response=list[content_bulk.BulkStaticPageResult],
)
def bulk_publish_static_pages(request, data: content_bulk.BulkStaticPageIn):
    """Owner only: drafts and unpublished ones go live. One result per item."""
    return content_bulk.run(
        data.ids,
        lambda key: static_pages.publish_page(request.auth, key),
    )


@router.post(
    "/static-pages/bulk/unpublish",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_bulk_unpublish",
    response=list[content_bulk.BulkStaticPageResult],
)
def bulk_unpublish_static_pages(request, data: content_bulk.BulkStaticPageIn):
    """Owner only: published ones come off the Storefront. One result per item."""
    return content_bulk.run(
        data.ids,
        lambda key: static_pages.unpublish(request.auth, key),
    )


@router.get(
    "/static-pages/{page}",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_get",
    response=AdminStaticPage,
)
def get_page(request, page: str):
    return static_pages.view(page)


@router.patch(
    "/static-pages/{page}",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_save",
    response=AdminStaticPage,
)
def save_page(request, page: str, data: StaticPagePatch):
    """Change the title or text. A published page's change is live at once, as its
    next version; 422 when it changes nothing."""
    changes = data.model_dump(exclude_unset=True, exclude_none=True)
    static_pages.save(request.auth, page, **changes)
    return static_pages.view(page)


@router.post(
    "/static-pages/{page}/submit",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_submit",
    response=AdminStaticPage,
)
def submit_page(request, page: str):
    """A draft goes to the Owner for approval. 422 when it has no text."""
    static_pages.submit(request.auth, page)
    return static_pages.view(page)


@router.post(
    "/static-pages/{page}/withdraw",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_withdraw",
    response=AdminStaticPage,
)
def withdraw_page(request, page: str):
    """Back to a draft; only the person who submitted it."""
    static_pages.withdraw(request.auth, page)
    return static_pages.view(page)


@router.delete(
    "/static-pages/{page}",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_delete",
    response={204: None},
)
def delete_page(request, page: str):
    """Remove a page with its versions and addresses. 409 for a Required page and one
    a Menu item points at."""
    static_pages.delete(request.auth, page)
    return 204, None


@router.post(
    "/static-pages/{page}/publish",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_publish",
    response=AdminStaticPage,
)
def publish_page(request, page: str):
    """A draft or unpublished page goes live. 422 when it has no text."""
    static_pages.publish_page(request.auth, page)
    return static_pages.view(page)


@router.post(
    "/static-pages/{page}/unpublish",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="static_pages_unpublish",
    response=AdminStaticPage,
)
def unpublish_page(request, page: str):
    """Take a page off the Storefront; Required pages cannot be."""
    static_pages.unpublish(request.auth, page)
    return static_pages.view(page)


@router.get(
    "/static-pages/{page}/versions",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_versions",
    response=list[AdminStaticPageRow],
)
def list_versions(request, page: str):
    """Every saved version of one page, newest first, with its earlier addresses."""
    old = static_pages.redirects(page)
    return [{**version_row(v), "redirects": old} for v in static_pages.versions(page)]


@router.get(
    "/static-pages/{page}/versions/{version}",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_get_version",
    response=AdminStaticPageVersion,
)
def get_version(request, page: str, version: int):
    v = static_pages.get_version(page, version)
    return {**version_row(v), "body": v.body}


@router.put(
    "/static-pages/{page}/slug",
    auth=requires(Perm.EDIT_STATIC_PAGES),
    operation_id="static_pages_change_slug",
    response=AdminStaticPage,
)
def change_slug(request, page: str, payload: SlugIn):
    """Give a page a new address, or with an empty one a new one made from its title.
    Addresses that were public keep redirecting to it."""
    static_pages.change_slug(request.user, page, payload.slug)
    return static_pages.view(page)
