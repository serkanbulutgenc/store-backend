"""When a Product's page last changed, as the sitemap reports it (store-infra#299).

The date is the parent Product's `date_updated`. Nothing moves it by itself (every save
names its fields), so each kind of change calls `touch`, and only when what a visitor
sees really changed: a scheduled import that rewrites the same values must not."""

from __future__ import annotations

from django.utils import timezone
from oscar.apps.catalogue.models import Product


def touch(product_id: int) -> None:
    """Date the parent Product `product_id` to now, without running its `save`."""
    Product.objects.filter(pk=product_id).update(date_updated=timezone.now())
