"""Static pages: immutable versions, each page's current version, publishing, search.

A page's text is never changed. Publishing inserts the next version, and a Consent
record keeps pointing at the version a Shopper accepted (docs/adr/0002, 0013).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from django.contrib.postgres.search import SearchHeadline
from django.contrib.postgres.search import SearchQuery
from django.contrib.postgres.search import SearchRank
from django.contrib.postgres.search import SearchVector
from django.db import IntegrityError
from django.db import transaction
from django.db.models import Max

from store_backend.api.errors import ConflictError
from store_backend.api.errors import NotFoundError
from store_backend.api.errors import UnprocessableError
from store_backend.services import audit
from store_backend.shop.models import REQUIRED_PAGE_META
from store_backend.shop.models import REQUIRED_PAGES
from store_backend.shop.models import StaticPageSlug
from store_backend.shop.models import StaticPageVersion

if TYPE_CHECKING:
    from store_backend.users.models import User

TITLE_MAX = 200
BODY_MAX = 200_000
MIN_QUERY = 2
SEARCH_LIMIT = 20
SEARCH_CONFIG = "turkish"
# Mark the matched words in an excerpt; plain characters, so no HTML is rendered.
MATCH_START = "«"
MATCH_STOP = "»"


SLUG_MAX = 100
SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# `/legal-pages/search` is declared before `/legal-pages/{slug}`, so a page called
# "search" could never be read. The storefront shows pages at `/yasal/<slug>`, which has
# no other top-level words to avoid.
RESERVED_SLUGS = frozenset({"search"})


def slug_of(page: str) -> str:
    """The page's current public slug."""
    row = StaticPageSlug.objects.filter(page=_known(page), is_current=True).first()
    if row is None:
        msg = "Sayfa bulunamadı."
        raise NotFoundError(msg)
    return row.slug


def page_for_slug(slug: str) -> str:
    """The page an address belongs to: its current slug or an earlier one."""
    page = (
        StaticPageSlug.objects.filter(slug=slug).values_list("page", flat=True).first()
    )
    if page is None:
        msg = "Sayfa bulunamadı."
        raise NotFoundError(msg)
    return page


def redirects(page: str) -> list[str]:
    """The earlier slugs of a page, oldest first; each redirects to the current one."""
    return list(
        StaticPageSlug.objects.filter(page=_known(page), is_current=False).values_list(
            "slug",
            flat=True,
        ),
    )


def redirects_by_page() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {page: [] for page in REQUIRED_PAGES}
    for page, slug in StaticPageSlug.objects.filter(is_current=False).values_list(
        "page",
        "slug",
    ):
        found[page].append(slug)
    return found


@transaction.atomic
def change_slug(actor: User, page: str, slug: str) -> str:
    """Give `page` a new public address. The old one stays and redirects to it; going
    back to an earlier address of the same page just makes that one current again."""
    _known(page)
    slug = slug.strip()
    if not slug or len(slug) > SLUG_MAX or not SLUG_PATTERN.fullmatch(slug):
        raise _invalid(
            field="slug",
            message=(
                "Adres küçük harf, rakam ve tek tire içermeli "
                f"(en fazla {SLUG_MAX} karakter)."
            ),
        )
    if slug in RESERVED_SLUGS:
        raise _invalid(field="slug", message="Bu adres sistem tarafından kullanılıyor.")
    rows = list(StaticPageSlug.objects.select_for_update().filter(page=page))
    current = next(row for row in rows if row.is_current)
    if slug == current.slug:
        raise _invalid(field="slug", message="Adres zaten bu.")
    if StaticPageSlug.objects.filter(slug=slug).exclude(page=page).exists():
        raise _invalid(
            field="slug",
            message="Bu adres başka bir sayfada kullanılıyor.",
        )
    earlier = next((row for row in rows if row.slug == slug), None)
    old = current.slug
    current.is_current = False
    current.save(update_fields=["is_current"])
    try:
        with transaction.atomic():
            if earlier is None:
                StaticPageSlug.objects.create(page=page, slug=slug, is_current=True)
            else:
                earlier.is_current = True
                earlier.save(update_fields=["is_current"])
    except IntegrityError:
        raise _invalid(
            field="slug",
            message="Bu adres başka bir sayfada kullanılıyor.",
        ) from None
    audit.record(
        actor,
        audit.Action.STATIC_PAGE_SLUG_CHANGED,
        target=("static_page", page),
        summary=f"Sayfa adresi değişti: {REQUIRED_PAGE_META[page][1]}",
        before={"slug": old},
        after={"slug": slug},
    )
    return slug


def _known(page: str) -> str:
    if page not in REQUIRED_PAGES:
        msg = "Sayfa bulunamadı."
        raise NotFoundError(msg)
    return page


def current_all() -> list[StaticPageVersion]:
    """The newest version of every page that has one, in the fixed page order."""
    newest = (
        StaticPageVersion.objects.order_by("page", "-version")
        .distinct("page")
        .select_related("created_by")
    )
    by_page = {v.page: v for v in newest}
    return [by_page[p] for p in REQUIRED_PAGES if p in by_page]


def current(page: str) -> StaticPageVersion:
    version = (
        StaticPageVersion.objects.filter(page=_known(page))
        .select_related("created_by")
        .order_by("-version")
        .first()
    )
    if version is None:
        msg = "Sayfa bulunamadı."
        raise NotFoundError(msg)
    return version


def current_versions() -> dict[str, str]:
    """`{page: "2"}` for every page: what checkout shows and records."""
    rows = StaticPageVersion.objects.values("page").annotate(v=Max("version"))
    return {row["page"]: str(row["v"]) for row in rows}


def get_version(page: str, number: int) -> StaticPageVersion:
    try:
        return StaticPageVersion.objects.select_related("created_by").get(
            page=_known(page),
            version=number,
        )
    except StaticPageVersion.DoesNotExist:
        msg = "Sürüm bulunamadı."
        raise NotFoundError(msg) from None


def versions(page: str) -> list[StaticPageVersion]:
    return list(
        StaticPageVersion.objects.filter(page=_known(page))
        .select_related("created_by")
        .order_by("-version"),
    )


def _invalid(field: str, message: str) -> UnprocessableError:
    return UnprocessableError(message, fields={field: [message]})


@transaction.atomic
def publish(actor: User, page: str, *, title: str, body: str) -> StaticPageVersion:
    """Save the next version of `page`; it is live at once. 422 when nothing changed."""
    _known(page)
    title = title.strip()
    body = body.strip()
    if not title:
        raise _invalid(field="title", message="Başlık boş olamaz.")
    if len(title) > TITLE_MAX:
        raise _invalid(
            field="title",
            message=f"En fazla {TITLE_MAX} karakter girilebilir.",
        )
    if not body:
        raise _invalid(field="body", message="Metin boş olamaz.")
    if len(body) > BODY_MAX:
        raise _invalid(
            field="body",
            message=f"En fazla {BODY_MAX} karakter girilebilir.",
        )
    # Lock the page's rows so two Owners saving at once cannot both take version N+1.
    existing = list(
        StaticPageVersion.objects.select_for_update()
        .filter(page=page)
        .order_by("-version")[:1],
    )
    latest = existing[0] if existing else None
    if latest and latest.title == title and latest.body.strip() == body:
        raise _invalid(field="body", message="Metinde değişiklik yok.")
    number = latest.version + 1 if latest else 1
    try:
        with transaction.atomic():
            saved = StaticPageVersion.objects.create(
                page=page,
                version=number,
                title=title,
                body=body,
                created_by=actor,
            )
    except IntegrityError:
        msg = (
            "Sayfa az önce başka biri tarafından güncellendi. Yenileyip tekrar deneyin."
        )
        raise ConflictError(msg, code="static_page_changed") from None
    audit.record(
        actor,
        audit.Action.STATIC_PAGE_PUBLISHED,
        target=saved,
        summary=f"Sayfa yayınlandı: {title} (sürüm {number})",
        before={"version": latest.version if latest else None},
        after={"version": number, "title": title},
    )
    return saved


def search(text: str) -> list[dict]:
    """Full-text search over the current version of every page, best match first."""
    text = text.strip()
    if len(text) < MIN_QUERY:
        return []
    vector = SearchVector("title", weight="A", config=SEARCH_CONFIG) + SearchVector(
        "body",
        weight="B",
        config=SEARCH_CONFIG,
    )
    query = SearchQuery(text, config=SEARCH_CONFIG, search_type="websearch")
    rows = (
        StaticPageVersion.objects.filter(pk__in=[v.pk for v in current_all()])
        .annotate(
            document=vector,
            rank=SearchRank(vector, query),
            excerpt=SearchHeadline(
                "body",
                query,
                config=SEARCH_CONFIG,
                start_sel=MATCH_START,
                stop_sel=MATCH_STOP,
                max_words=30,
                min_words=12,
            ),
        )
        .filter(document=query)
        .order_by("-rank", "page")[:SEARCH_LIMIT]
    )
    return [
        {
            "page": row.page,
            "slug": slug_of(row.page),
            "title": row.title,
            "version": row.version,
            "excerpt": " ".join(row.excerpt.split()),
        }
        for row in rows
    ]
