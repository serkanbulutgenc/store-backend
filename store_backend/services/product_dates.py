"""When a Product's page last changed, as the sitemap reports it (store-infra#299).

The date is the parent Product's `date_updated`. Nothing moves it by itself (every save
names its fields), so each kind of change calls `touch`, and only when what a visitor
sees really changed: a scheduled import that rewrites the same values must not."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.utils import timezone
from oscar.apps.catalogue.models import Product

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime


def touch(product_id: int) -> None:
    """Date the parent Product `product_id` to now, without running its `save`."""
    Product.objects.filter(pk=product_id).update(date_updated=timezone.now())


def at_least(product_ids: Iterable[int], when: datetime) -> None:
    """Date the Products that are older than `when` to it: a change that took effect
    then, with nothing saved. A newer date stays."""
    Product.objects.filter(pk__in=product_ids, date_updated__lt=when).update(
        date_updated=when,
    )
