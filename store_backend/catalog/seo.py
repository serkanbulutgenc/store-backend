"""Public crawler files. Django knows the catalogue; the storefront serves these on the
one public origin by proxying `/robots.txt` and `/sitemap.xml` here."""

from __future__ import annotations

from xml.sax.saxutils import escape

from django.http import HttpResponse
from django.views.decorators.http import require_GET

from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.services import campaign_pages
from store_backend.services import catalog
from store_backend.services import categories
from store_backend.services import collections
from store_backend.services import static_pages

DISALLOWED = (
    "/admin",
    "/sepet",
    "/odeme",
    "/hesap",
    "/siparis-takip",
    "/api",
)


def public_origin(request) -> str:
    """The shop's public origin as forwarded by the storefront (Django is private)."""
    proto = request.headers.get("x-forwarded-proto", request.scheme).split(",")[0]
    host = request.headers.get("x-forwarded-host", request.get_host()).split(",")[0]
    return f"{proto.strip()}://{host.strip()}"


@require_GET
def robots_txt(request):
    lines = ["User-agent: *", "Allow: /"]
    # The route, what is under it and its query strings; not a Static page whose
    # address merely starts the same way, such as `/odeme-yontemleri`.
    lines += [f"Disallow: {path}{end}" for path in DISALLOWED for end in "$/?"]
    lines.append(f"Sitemap: {public_origin(request)}/sitemap.xml")
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain")


@require_GET
def sitemap_xml(request):
    origin = public_origin(request)
    entries: list[tuple[str, str | None]] = [("/", None)]
    entries += [
        (f"{categories.PATH_PREFIX}{slug}", None)
        for slug in categories.visible().order_by("path").values_list("slug", flat=True)
    ]
    products = (
        ProductProfile.objects.filter(status=ProductStatus.PUBLISHED)
        .order_by("slug")
        .values_list("slug", "product__date_updated")
    )
    entries += [
        (catalog.product_path(slug), updated.date().isoformat())
        for slug, updated in products
    ]
    entries += [
        (collections.path(c), None) for c in collections.public().order_by("slug")
    ]
    entries.append(("/kampanyalar", None))
    entries += [
        (campaign_pages.path(page), None)
        for page in campaign_pages.running().order_by("slug")
    ]
    entries.append(("/iletisim", None))
    entries += static_pages.sitemap_entries()
    body = "".join(
        f"<url><loc>{escape(origin + path)}</loc>"
        + (f"<lastmod>{lastmod}</lastmod>" if lastmod else "")
        + "</url>"
        for path, lastmod in entries
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{body}</urlset>"
    )
    return HttpResponse(xml, content_type="application/xml")
