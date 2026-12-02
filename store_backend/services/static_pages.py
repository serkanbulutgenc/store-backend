"""Static pages: drafts, publishing, addresses, immutable versions, search.

A page's working text may change while it is not live. Each time text goes live it is
saved as the next version, which never changes, and a Consent record keeps pointing at
the version a Shopper accepted (docs/adr/0002, 0013).
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING
from typing import Any

from django.contrib.postgres.search import SearchHeadline
from django.contrib.postgres.search import SearchQuery
from django.contrib.postgres.search import SearchRank
from django.contrib.postgres.search import SearchVector
from django.db import IntegrityError
from django.db import transaction
from django.db.models import Max

from store_backend.api.errors import ConflictError
from store_backend.api.errors import ForbiddenError
from store_backend.api.errors import NotFoundError
from store_backend.api.errors import UnprocessableError
from store_backend.services import approval
from store_backend.services import audit
from store_backend.services.catalog import slugify_tr
from store_backend.shop.models import REQUIRED_PAGES
from store_backend.shop.models import MenuItem
from store_backend.shop.models import StaticPage
from store_backend.shop.models import StaticPageSlug
from store_backend.shop.models import StaticPageVersion
from store_backend.staff.models import ApprovalStatus
from store_backend.staff.permissions import Perm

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
# Pages live at `/<slug>`, so a page may not take an address the Storefront uses: add
# every new top-level route here, after checking existing page URLs (ADR 0013). "search"
# is here because `/legal-pages/search` would hide a page of that name.
RESERVED_SLUGS = frozenset(
    {
        "admin",
        "api",
        "ara",
        "collections",
        "hesap",
        "iletisim",
        "kampanyalar",
        "kategori",
        "media",
        "odeme",
        "search",
        "sepet",
        "siparis-onayi",
        "siparis-takip",
        "stok-bildirimi",
        "urun",
        "yasal",
    },
)
# The address of a page whose title has no letter or digit to make one from.
FALLBACK_SLUG = "sayfa"
# How often an automatic address is tried when others are taking addresses too.
SLUG_ATTEMPTS = 5


def _clean(changes: dict[str, Any], item: StaticPage | None) -> dict[str, Any]:
    cleaned = {}
    if "title" in changes or item is None:
        cleaned["title"] = _clean_title(changes.get("title") or "")
    if "body" in changes:
        cleaned["body"] = _clean_body(changes["body"])
    return cleaned


def _clean_title(title: str) -> str:
    title = title.strip()
    if not title:
        raise _invalid(field="title", message="Başlık boş olamaz.")
    if len(title) > TITLE_MAX:
        raise _invalid(
            field="title",
            message=f"En fazla {TITLE_MAX} karakter girilebilir.",
        )
    return title


def _clean_body(body: str) -> str:
    body = body.strip()
    if len(body) > BODY_MAX:
        raise _invalid(
            field="body",
            message=f"En fazla {BODY_MAX} karakter girilebilir.",
        )
    return body


def _refuse_required(page: StaticPage) -> None:
    if page.is_required:
        msg = "Zorunlu sayfa yayından kaldırılamaz ve silinemez."
        raise ConflictError(msg, code="static_page_required")


def _owner_only_if_required(actor: User, page: StaticPage) -> None:
    """Staff read a Required page but never change it: its text is contract text."""
    if page.is_required and not approval.can_manage(actor, KIND):
        msg = "Zorunlu sayfayı yalnızca sahip değiştirebilir."
        raise ForbiddenError(msg, code="static_page_required")


def _require_body(body: str) -> None:
    if not body:
        raise _invalid(field="body", message="Metin boş olamaz.")


def _latest(key: str) -> StaticPageVersion | None:
    return StaticPageVersion.objects.filter(page=key).order_by("-version").first()


def _same_text(version: StaticPageVersion, title: str, body: str) -> bool:
    return (version.title, version.body.strip()) == (title, body)


def _keep_version(actor: User, page: StaticPage) -> StaticPageVersion:
    """Save the text that is going live as the next version, unless it is the newest
    version's text already."""
    latest = _latest(page.key)
    if latest and _same_text(latest, page.title, page.body):
        return latest
    return StaticPageVersion.objects.create(
        page=page.key,
        version=latest.version + 1 if latest else 1,
        title=page.title,
        body=page.body,
        created_by=actor,
    )


def _went_live(page: StaticPage, actor: User) -> None:
    """The page's text is now what Shoppers see: it must not be empty, is kept as a
    version, and its address is one that redirects from now on."""
    _require_body(page.body)
    _keep_version(actor, page)
    StaticPageSlug.objects.filter(page=page.key, is_current=True).update(
        was_published=True,
    )


KIND = approval.register(
    approval.Kind(
        key="static_page",
        label="Sayfa",
        model=StaticPage,
        manage_perm=Perm.MANAGE_STATIC_PAGES,
        edit_perm=Perm.EDIT_STATIC_PAGES,
        fields=("title", "body"),
        title=lambda page: page.title,
        clean=_clean,
        check_unpublish=_refuse_required,
        save_version=_went_live,
    ),
)


def _missing() -> NotFoundError:
    return NotFoundError("Sayfa bulunamadı.")


def find(key: str) -> StaticPage | None:
    return StaticPage.objects.filter(key=key).first()


def get(key: str) -> StaticPage:
    page = find(key)
    if page is None:
        raise _missing()
    return page


def required(key: str) -> StaticPage:
    """A Required page: all the old "Legal page" endpoints change."""
    page = get(key)
    if not page.is_required:
        raise _missing()
    return page


def lock_existing(keys: set[str]) -> set[str]:
    """Which of `keys` are pages, holding them until the transaction ends so none is
    deleted while something is being linked to it."""
    rows = StaticPage.objects.select_for_update().filter(key__in=keys).order_by("pk")
    return {page.key for page in rows}


def link(key: str) -> tuple[str, str, bool] | None:
    """A page as a link to it: title, Storefront address and whether Shoppers can
    open it. None when there is no such page."""
    page = find(key)
    if page is None:
        return None
    public = page.status == ApprovalStatus.PUBLISHED
    return page.title, path(slug_of(key)), public


def _latest_numbers() -> dict[str, int]:
    rows = StaticPageVersion.objects.values("page").annotate(v=Max("version"))
    return {row["page"]: row["v"] for row in rows}


def _summary(page: StaticPage, slug: str, version: int | None) -> dict[str, Any]:
    return {
        "page": page.key,
        "slug": slug,
        "title": page.title,
        "status": page.status,
        "is_required": page.is_required,
        "version": version,
        "has_pending_change": approval.has_pending_change(KIND, page.pk),
        "published_at": page.published_at,
        "updated_at": page.updated_at,
    }


def _pending_change(page: StaticPage) -> dict[str, Any] | None:
    change = approval.pending_change(KIND, page.pk)
    if change is None:
        return None
    return {
        "title": change.payload.get("title", page.title),
        "body": change.payload.get("body", page.body),
        "submitted_by": change.submitted_by.email if change.submitted_by else None,
        "updated_at": change.updated_at,
    }


def view(key: str) -> dict[str, Any]:
    """One page as the Dashboard edits it."""
    page = get(key)
    latest = _latest(key)
    return {
        **_summary(page, slug_of(key), latest.version if latest else None),
        "body": page.body,
        "redirects": redirects(key),
        "rejection_reason": page.rejection_reason,
        "pending_change": _pending_change(page),
    }


def listing() -> list[dict[str, Any]]:
    """Every page: the Required ones in their fixed order, then the others by title."""
    slugs = dict(
        StaticPageSlug.objects.filter(is_current=True).values_list("page", "slug"),
    )
    numbers = _latest_numbers()
    return [
        _summary(page, slugs[page.key], numbers.get(page.key))
        for page in _in_order(StaticPage.objects.all())
    ]


def _in_order(pages) -> list[StaticPage]:
    position = {key: i for i, key in enumerate(REQUIRED_PAGES)}
    return sorted(
        pages,
        key=lambda p: (position.get(p.key, len(position)), p.title.casefold(), p.pk),
    )


@transaction.atomic
def create(actor: User, *, title: str, body: str = "", slug: str = "") -> StaticPage:
    """A new draft. Without `slug` its address is made from the title, once."""
    typed = _typed_slug(slug, None) if slug.strip() else ""
    page = approval.create(actor, KIND, title=title, body=body)
    if typed:
        _add_slug(page.key, typed)
    else:
        _use_automatic_slug([], page)
    return page


@transaction.atomic
def publish_page(actor: User, key: str) -> None:
    """Publish a draft, or an unpublished page again."""
    approval.publish(actor, KIND, _locked(key).pk)


def unpublish(actor: User, key: str) -> None:
    """Shoppers no longer see the page, and it is kept."""
    approval.unpublish(actor, KIND, get(key).pk)


@transaction.atomic
def save(actor: User, key: str, **changes: str) -> None:
    """Change the title or text given. The Owner's change to a published page is live
    at once, as its next version, and 422 when it changes nothing; Staff's is held as
    the page's one Pending change."""
    page = _locked(key)
    _owner_only_if_required(actor, page)
    live = page.status == ApprovalStatus.PUBLISHED and approval.can_manage(actor, KIND)
    before = (page.title, page.body)
    saved = approval.edit(actor, KIND, page.pk, **changes)
    if not live:
        return
    if (saved.title, saved.body) == before:
        raise _unchanged()
    approval.keep_version(KIND, saved, actor)


@transaction.atomic
def submit(actor: User, key: str) -> None:
    """A draft goes to the Owner for approval; 422 when it has no text."""
    page = _locked(key)
    _owner_only_if_required(actor, page)
    _require_body(page.body)
    approval.submit(actor, KIND, page.pk)


@transaction.atomic
def withdraw(actor: User, key: str) -> None:
    """Back to a draft; only the person who submitted it."""
    page = _locked(key)
    _owner_only_if_required(actor, page)
    approval.withdraw(actor, KIND, page.pk)


@transaction.atomic
def delete(actor: User, key: str) -> None:
    """Remove a page, its versions and all its addresses. Refused for a Required page,
    one with a pending change, and one a Menu item points at."""
    page = _locked(key)
    _refuse_required(page)
    approval.refuse_pending_change(KIND, page.pk)
    links = MenuItem.objects.filter(static_page=key).count()
    if links:
        msg = f"Bu sayfaya {links} menü öğesi bağlı; önce menüden kaldırın."
        raise ConflictError(msg, code="static_page_in_menu")
    audit.record(
        actor,
        audit.Action.STATIC_PAGE_DELETED,
        target=("static_page", key),
        summary=f"Sayfa silindi: {page.title}",
        before={"title": page.title, "slug": slug_of(key)},
    )
    StaticPageSlug.objects.filter(page=key).delete()
    StaticPageVersion.objects.filter(page=key).purge()
    approval.forget(KIND, page.pk)
    page.delete()


def _locked(key: str) -> StaticPage:
    """The page, locked so two people cannot both take its next version number."""
    page = StaticPage.objects.select_for_update().filter(key=key).first()
    if page is None:
        raise _missing()
    return page


def _unchanged() -> UnprocessableError:
    return _invalid(field="body", message="Metinde değişiklik yok.")


def _free_slug(title: str, key: str) -> str:
    """An address made from `title` that is not reserved and no other page uses or
    has used."""
    base = slugify_tr(title).replace("_", "-")
    base = re.sub(r"-{2,}", "-", base)[:SLUG_MAX].strip("-") or FALLBACK_SLUG
    taken = StaticPageSlug.objects.exclude(page=key)
    candidate, number = base, 1
    while candidate in RESERVED_SLUGS or taken.filter(slug=candidate).exists():
        number += 1
        suffix = f"-{number}"
        candidate = base[: SLUG_MAX - len(suffix)].rstrip("-") + suffix
    return candidate


def slug_of(page: str) -> str:
    """The page's current public slug."""
    row = StaticPageSlug.objects.filter(page=_known(page), is_current=True).first()
    if row is None:
        raise _missing()
    return row.slug


def page_for_slug(slug: str) -> str:
    """The published page an address belongs to: its current slug or an earlier one."""
    published = StaticPage.objects.filter(status=ApprovalStatus.PUBLISHED)
    page = (
        StaticPageSlug.objects.filter(slug=slug, page__in=published.values("key"))
        .values_list("page", flat=True)
        .first()
    )
    if page is None:
        raise _missing()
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
    found: defaultdict[str, list[str]] = defaultdict(list)
    for page, slug in StaticPageSlug.objects.filter(is_current=False).values_list(
        "page",
        "slug",
    ):
        found[page].append(slug)
    return found


@transaction.atomic
def change_slug(actor: User, key: str, slug: str) -> str:
    """Give a page a new public address, or with an empty `slug` one made from its
    current title. An address that was public stays and redirects to the new one;
    going back to it just makes it current again. Not part of a pending change, so the
    Owner may do it while one waits. Staff may only until the page was first
    published."""
    page = _locked(key)
    rows = list(StaticPageSlug.objects.select_for_update().filter(page=key))
    if not approval.can_manage(actor, KIND) and (
        page.is_required or any(row.was_published for row in rows)
    ):
        msg = "Yayınlanmış bir sayfanın adresini yalnızca sahip değiştirebilir."
        raise ForbiddenError(msg, code="static_page_slug_owner_only")
    current = next(row for row in rows if row.is_current)
    typed = ""
    if slug.strip():
        typed = _typed_slug(slug, key)
        if typed == current.slug:
            raise _invalid(field="slug", message="Adres zaten bu.")
    elif _free_slug(page.title, key) == current.slug:
        return current.slug
    old = current.slug
    if current.was_published:
        current.is_current = False
        current.save(update_fields=["is_current"])
    else:
        current.delete()
    live = page.status == ApprovalStatus.PUBLISHED
    if typed:
        _use_slug(rows, key, typed, live=live)
        new = typed
    else:
        new = _use_automatic_slug(rows, page, live=live)
    page.save(update_fields=["updated_at"])
    audit.record(
        actor,
        audit.Action.STATIC_PAGE_SLUG_CHANGED,
        target=("static_page", key),
        summary=f"Sayfa adresi değişti: {page.title}",
        before={"slug": old},
        after={"slug": new},
    )
    return new


def _use_slug(
    rows: list[StaticPageSlug],
    key: str,
    slug: str,
    *,
    live: bool,
) -> None:
    """Make `slug` the page's current address; `rows` are the ones it has had."""
    earlier = next((row for row in rows if row.slug == slug), None)
    if earlier is None:
        _add_slug(key, slug, was_published=live)
        return
    earlier.is_current = True
    earlier.was_published = earlier.was_published or live
    earlier.save(update_fields=["is_current", "was_published"])


def _use_automatic_slug(
    rows: list[StaticPageSlug],
    page: StaticPage,
    *,
    live: bool = False,
) -> str:
    """Give the page an address made from its title. Another request may take the
    same one first, so then the next free one is used."""
    for _ in range(SLUG_ATTEMPTS - 1):
        slug = _free_slug(page.title, page.key)
        try:
            _use_slug(rows, page.key, slug, live=live)
        except UnprocessableError:
            continue
        return slug
    slug = _free_slug(page.title, page.key)
    _use_slug(rows, page.key, slug, live=live)
    return slug


def _typed_slug(slug: str, page: str | None) -> str:
    """A typed address, checked: well formed, not the Storefront's, and no other
    page's now or before."""
    slug = slug.strip()
    if len(slug) > SLUG_MAX or not SLUG_PATTERN.fullmatch(slug):
        raise _invalid(
            field="slug",
            message=(
                "Adres küçük harf, rakam ve tek tire içermeli "
                f"(en fazla {SLUG_MAX} karakter)."
            ),
        )
    if slug in RESERVED_SLUGS:
        raise _invalid(field="slug", message="Bu adres sistem tarafından kullanılıyor.")
    if StaticPageSlug.objects.filter(slug=slug).exclude(page=page).exists():
        raise _slug_taken()
    return slug


def _slug_taken() -> UnprocessableError:
    return _invalid(field="slug", message="Bu adres başka bir sayfada kullanılıyor.")


def _add_slug(page: str, slug: str, *, was_published: bool = False) -> None:
    """The page's new current address; refused if another page took it just now."""
    try:
        with transaction.atomic():
            StaticPageSlug.objects.create(
                page=page,
                slug=slug,
                is_current=True,
                was_published=was_published,
            )
    except IntegrityError:
        raise _slug_taken() from None


def _known(key: str) -> str:
    return get(key).key


def current_required() -> list[StaticPageVersion]:
    """The newest version of every Required page, in the fixed page order."""
    newest = (
        StaticPageVersion.objects.filter(page__in=REQUIRED_PAGES)
        .order_by("page", "-version")
        .distinct("page")
        .select_related("created_by")
    )
    by_page = {v.page: v for v in newest}
    return [by_page[p] for p in REQUIRED_PAGES if p in by_page]


def published_versions() -> list[StaticPageVersion]:
    """The newest version of every published page, in the order of `listing`."""
    pages = _in_order(StaticPage.objects.filter(status=ApprovalStatus.PUBLISHED))
    newest = {
        v.page: v
        for v in StaticPageVersion.objects.filter(page__in=[p.key for p in pages])
        .order_by("page", "-version")
        .distinct("page")
    }
    return [newest[p.key] for p in pages if p.key in newest]


def path(slug: str) -> str:
    """The Storefront address of a page."""
    return f"/{slug}"


def sitemap_entries() -> list[tuple[str, str]]:
    """`(path, last change)` for every published page."""
    slugs = dict(
        StaticPageSlug.objects.filter(is_current=True).values_list("page", "slug"),
    )
    return [
        (path(slugs[v.page]), v.created_at.date().isoformat())
        for v in published_versions()
    ]


def current(page: str) -> StaticPageVersion:
    version = (
        StaticPageVersion.objects.filter(page=_known(page))
        .select_related("created_by")
        .order_by("-version")
        .first()
    )
    if version is None:
        raise _missing()
    return version


def current_versions() -> dict[str, str]:
    """`{page: "2"}` for every Required page: what checkout shows and records."""
    return {
        page: str(number)
        for page, number in _latest_numbers().items()
        if page in REQUIRED_PAGES
    }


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
def publish_required(
    actor: User,
    key: str,
    *,
    title: str,
    body: str,
) -> StaticPageVersion:
    """Save the next version of a Required page; it is live at once. 422 when nothing
    changed. The old endpoints' save."""
    required(key)
    page = _locked(key)
    title = _clean_title(title)
    body = _clean_body(body)
    _require_body(body)
    latest = _latest(key)
    if latest and _same_text(latest, title, body):
        raise _unchanged()
    page.title, page.body = title, body
    page.save(update_fields=["title", "body", "updated_at"])
    saved = _keep_version(actor, page)
    audit.record(
        actor,
        audit.Action.STATIC_PAGE_PUBLISHED,
        target=saved,
        summary=f"Sayfa yayınlandı: {title} (sürüm {saved.version})",
        before={"version": latest.version if latest else None},
        after={"version": saved.version, "title": title},
    )
    return saved


def search(text: str) -> list[dict]:
    """Full-text search over the current version of every Required page, best match
    first."""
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
        StaticPageVersion.objects.filter(pk__in=[v.pk for v in current_required()])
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
