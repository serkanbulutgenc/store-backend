# ruff: noqa: F811
"""A Campaign changes the shown price, so it moves the date of the Products it reaches:
when the Owner changes it, and when its start or end passes (store-infra#299)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from store_backend.catalog.models import Campaign
from store_backend.catalog.tasks import date_campaign_boundaries
from store_backend.catalog.tests.test_sitemap import OLD
from store_backend.catalog.tests.test_sitemap import backdate
from store_backend.catalog.tests.test_sitemap import dated
from store_backend.catalog.tests.test_sitemap import dress
from store_backend.catalog.tests.test_sitemap import shop  # noqa: F401
from store_backend.catalog.tests.test_sitemap import today
from store_backend.services import campaign_admin
from store_backend.staff.tests.conftest import owner  # noqa: F401

pytestmark = pytest.mark.django_db


def create(owner, product, **kwargs):
    return campaign_admin.create(
        owner,
        name="İndirim",
        percentage=Decimal(20),
        product_ids=[product.pk],
        category_ids=[],
        collection_ids=[],
        **kwargs,
    )


def days(n):
    return timezone.now() + timedelta(days=n)


def test_a_campaign_that_starts_at_once_moves_the_date(shop, owner):
    product = dress(shop)
    create(owner, product)
    assert dated() == today()


def test_a_campaign_still_to_start_moves_nothing(shop, owner):
    product = dress(shop)
    create(owner, product, starts_at=days(3))
    date_campaign_boundaries()
    assert dated() == OLD


@pytest.mark.parametrize(
    "change",
    [
        lambda o, c: campaign_admin.deactivate(o, c.pk),
        lambda o, c: campaign_admin.delete(o, c.pk),
        lambda o, c: campaign_admin.edit(o, c.pk, percentage=Decimal(30)),
    ],
    ids=["switched off", "deleted", "percentage changed"],
)
def test_changing_a_running_campaign_moves_the_date(shop, owner, change):
    product = dress(shop)
    campaign = create(owner, product)
    backdate(product)
    change(owner, campaign)
    assert dated() == today()


def test_switching_a_campaign_back_on_moves_the_date(shop, owner):
    product = dress(shop)
    campaign = create(owner, product, is_active=False)
    assert dated() == OLD
    campaign_admin.activate(owner, campaign.pk)
    assert dated() == today()


def test_renaming_a_campaign_moves_nothing(shop, owner):
    product = dress(shop)
    campaign = create(owner, product)
    backdate(product)
    campaign_admin.edit(owner, campaign.pk, name="Yaz indirimi")
    assert dated() == OLD


@pytest.mark.parametrize(
    ("starts", "ends", "boundary"),
    [(-2, None, -2), (-5, -1, -1)],
    ids=["started", "ended"],
)
def test_a_passed_start_or_end_dates_the_product_to_it(
    shop,
    owner,
    starts,
    ends,
    boundary,
):
    product = dress(shop)
    campaign = create(owner, product, starts_at=days(3))
    # Time passes: nothing in the shop is saved when a start or an end goes by.
    Campaign.objects.filter(pk=campaign.pk).update(
        starts_at=days(starts),
        ends_at=None if ends is None else days(ends),
    )
    date_campaign_boundaries()
    assert dated() == days(boundary).date().isoformat()


def test_a_passed_boundary_never_moves_a_date_back(shop, owner):
    product = dress(shop)
    campaign = create(owner, product, starts_at=days(3))
    Campaign.objects.filter(pk=campaign.pk).update(starts_at=days(-2))
    create(owner, product)  # dates the Product today
    date_campaign_boundaries()
    assert dated() == today()


@pytest.mark.parametrize(
    "state",
    [
        {"starts_at": -2, "is_active": False},
        {"starts_at": -30},
    ],
    ids=["switched off", "long past"],
)
def test_other_boundaries_move_nothing(shop, owner, state):
    product = dress(shop)
    campaign = create(owner, product, starts_at=days(3))
    Campaign.objects.filter(pk=campaign.pk).update(
        starts_at=days(state["starts_at"]),
        is_active=state.get("is_active", True),
    )
    date_campaign_boundaries()
    assert dated() == OLD
