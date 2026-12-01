"""The old "Legal page" names of the Dashboard's Static page endpoints. To be removed
once the Dashboard no longer calls them (ADR 0013)."""

from __future__ import annotations

from ninja import Router

from store_backend.api.errors import UnprocessableError
from store_backend.api.permissions import requires
from store_backend.services import static_pages
from store_backend.shop import static_pages_admin_api as static_api
from store_backend.shop.static_pages_admin_api import PublishIn  # noqa: TC001
from store_backend.shop.static_pages_admin_api import SlugIn  # noqa: TC001
from store_backend.staff.permissions import Perm

router = Router(tags=["legal"])


class AdminLegalRow(static_api.AdminStaticPageRow):
    pass


class AdminLegalVersion(static_api.AdminStaticPageVersion):
    pass


@router.get(
    "/legal-pages",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="legal_pages_list",
    response=list[AdminLegalRow],
    deprecated=True,
)
def list_pages(request):
    """The current version of every Required page, with the earlier addresses that
    redirect."""
    old = static_pages.redirects_by_page()
    return [
        {**static_api.version_row(v), "redirects": old[v.page]}
        for v in static_pages.current_required()
    ]


@router.get(
    "/legal-pages/{page}/versions",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="legal_pages_versions",
    response=list[AdminLegalRow],
    deprecated=True,
)
def list_versions(request, page: str):
    """Every saved version of one page, newest first, with its earlier addresses."""
    return static_api.list_versions(request, page)


@router.get(
    "/legal-pages/{page}/versions/{version}",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="legal_pages_get_version",
    response=AdminLegalVersion,
    deprecated=True,
)
def get_version(request, page: str, version: int):
    return static_api.get_version(request, page, version)


@router.post(
    "/legal-pages/{page}/versions",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="legal_pages_publish",
    response={201: AdminLegalVersion},
    deprecated=True,
)
def publish_version(request, page: str, data: PublishIn):
    """Save the next version. It is live on the Storefront at once; 422 if unchanged."""
    v = static_pages.publish_required(
        request.auth,
        page,
        title=data.title,
        body=data.body,
    )
    return 201, {**static_api.version_row(v), "body": v.body}


@router.put(
    "/legal-pages/{page}/slug",
    auth=requires(Perm.MANAGE_STATIC_PAGES),
    operation_id="legal_pages_change_slug",
    response=AdminLegalRow,
    deprecated=True,
)
def change_slug(request, page: str, payload: SlugIn):
    """Give a page a new address. The old one keeps redirecting to it; the page's
    versions and the Consent records that point at them do not move."""
    if not payload.slug.strip():
        msg = "Adres boş olamaz."
        raise UnprocessableError(msg, fields={"slug": [msg]})
    static_pages.required(page)
    static_pages.change_slug(request.user, page, payload.slug)
    current = static_pages.current(page)
    return {
        **static_api.version_row(current),
        "redirects": static_pages.redirects(page),
    }
