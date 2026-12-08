"""Old addresses of Collections and Campaign pages (store-infra#298). A renamed page
keeps its earlier slugs as rows that point at the page itself, so several renames are
still one hop."""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

if TYPE_CHECKING:
    from django.db.models import Model
    from django.db.models import QuerySet


def remember(page: Any, old_slug: str) -> None:
    """Call after saving `page`, with the slug it had before. The slugs of a page that
    was never published are dropped: nobody can have a link to them."""
    if page.slug == old_slug or page.published_at is None:
        return
    # Going back to an old address makes it current again.
    page.slug_redirects.filter(old_slug=page.slug).delete()
    page.slug_redirects.create(old_slug=old_slug)


def held_by_another(model: type[Model], slug: str, *, ignore: int | None) -> bool:
    """Whether `slug` is the current or an old address of a different page."""
    others = model.objects.exclude(pk=ignore)
    return (
        others.filter(slug=slug).exists()
        or others.filter(slug_redirects__old_slug=slug).exists()
    )


def find(pages: QuerySet, slug: str) -> Any | None:
    """The page of `pages` at `slug`, or else the one that used to be there."""
    return (
        pages.filter(slug=slug).first()
        or pages.filter(slug_redirects__old_slug=slug).first()
    )
