"""The old "Legal page" names of the public Static page endpoints, plus the search only
they have. To be removed once the Storefront no longer calls them (ADR 0013)."""

from __future__ import annotations

from ninja import Query
from ninja import Router
from ninja import Schema

from store_backend.services import static_pages
from store_backend.shop import static_pages_api

router = Router(tags=["legal"])


class LegalPageRow(static_pages_api.StaticPageRow):
    pass


class LegalPageOut(static_pages_api.StaticPageOut):
    pass


class LegalSearchHit(LegalPageRow):
    excerpt: str


class SearchParams(Schema):
    q: str = ""


@router.get(
    "/legal-pages",
    auth=None,
    operation_id="legal_list_public",
    response=list[LegalPageRow],
    deprecated=True,
)
def list_pages(request):
    """The current version of every Legal page."""
    return [static_pages_api.row(v) for v in static_pages.current_required()]


# Declared before `/legal-pages/{slug}` so "search" is never read as a slug.
@router.get(
    "/legal-pages/search",
    auth=None,
    operation_id="legal_search",
    response=list[LegalSearchHit],
    deprecated=True,
)
def search_pages(request, params: Query[SearchParams]):
    """Full-text search over the current Legal pages; matches are marked « »."""
    return static_pages.search(params.q)


@router.get(
    "/legal-pages/{slug}",
    auth=None,
    operation_id="legal_get_public",
    response=LegalPageOut,
    deprecated=True,
)
def get_page(request, slug: str):
    return static_pages_api.get_page(request, slug)


@router.get(
    "/legal-pages/{slug}/versions/{version}",
    auth=None,
    operation_id="legal_get_public_version",
    response=LegalPageOut,
    deprecated=True,
)
def get_page_version(request, slug: str, version: int):
    """An older text, so a Consent record can show what a Shopper accepted."""
    return static_pages_api.get_page_version(request, slug, version)
