"""The public Product feed that Merchant Center fetches; the storefront proxies
`/feeds/google.xml` here, as it does the sitemap."""

from __future__ import annotations

from django.http import HttpResponse
from django.views.decorators.http import require_GET

from store_backend.services import google_feed


@require_GET
def google_feed_xml(request):
    body = google_feed.render(google_feed.entries())
    return HttpResponse(body, content_type="application/xml")
