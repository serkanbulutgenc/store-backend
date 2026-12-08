# ruff: noqa: F811
"""The sitemap lists every indexable page, and a Product's date is the day its page
last changed (store-infra#299)."""

from __future__ import annotations

import re
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone
from oscar.apps.catalogue.models import Product

from store_backend.catalog.models import CampaignPage
from store_backend.catalog.models import Collection
from store_backend.catalog.models import CollectionProduct
from store_backend.catalog.models import CollectionStatus
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductStatus
from store_backend.catalog.tests.test_media import make_file
from store_backend.catalog.tests.test_storefront_api import Shop
from store_backend.services import attributes
from store_backend.services import catalog
from store_backend.services import media
from store_backend.staff.models import ApprovalStatus
from store_backend.staff.tests.conftest import owner  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def shop():
    return Shop()


def sitemap() -> dict[str, str | None]:
    """Path -> last-changed date (None when the entry has none)."""
    body = Client().get("/sitemap.xml").content.decode()
    found = re.findall(
        r"<url><loc>http://testserver([^<]*)</loc>(?:<lastmod>([^<]*)</lastmod>)?</url>",
        body,
    )
    return {path: date or None for path, date in found}


OLD = "2020-01-01"


def dress(shop, **kwargs):
    """A published Product whose date is set back, so that a move shows: the date has
    no time of day, and a Product made by a test is already dated today."""
    product = shop.product("Elbise", [(shop.black, "M", 2)], **kwargs)
    backdate(product)
    return product


def backdate(product):
    Product.objects.filter(pk=product.pk).update(
        date_updated=datetime(2020, 1, 1, 12, tzinfo=UTC),
    )


def dated(slug="elbise"):
    return sitemap()[f"/urun/{slug}"]


def today():
    return timezone.now().date().isoformat()


def collection(shop, slug, *, status=CollectionStatus.PUBLISHED, empty=False):
    made = Collection.objects.create(name=slug, slug=slug, status=status)
    if not empty:
        product = shop.product(f"{slug} elbisesi", [(shop.black, "M", 1)])
        CollectionProduct.objects.create(collection=made, product=product, position=0)
    return made


def campaign_page(slug, *, status=ApprovalStatus.PUBLISHED, starts=None, ends=None):
    now = timezone.now()
    CampaignPage.objects.create(
        title=slug,
        slug=slug,
        status=status,
        starts_at=None if starts is None else now + timedelta(days=starts),
        ends_at=None if ends is None else now + timedelta(days=ends),
    )


# --- which pages --------------------------------------------------------------------


def test_lists_collections_campaign_pages_and_the_fixed_pages_without_dates(shop):
    collection(shop, "yaz")
    campaign_page("bahar", starts=-1, ends=1)

    listed = sitemap()

    for path in ("/collections/yaz", "/kampanyalar", "/kampanyalar/bahar", "/iletisim"):
        assert path in listed, path
        assert listed[path] is None, path


def test_leaves_out_pages_a_visitor_cannot_see_or_that_have_ended(shop):
    collection(shop, "taslak", status=CollectionStatus.DRAFT)
    collection(shop, "kaldirilan", status=CollectionStatus.UNPUBLISHED)
    collection(shop, "bos", empty=True)
    campaign_page("kampanya-taslak", status=ApprovalStatus.DRAFT)
    campaign_page("kaldirilan-kampanya", status=ApprovalStatus.UNPUBLISHED)
    campaign_page("gelecek", starts=1)
    campaign_page("biten", ends=-1)

    listed = sitemap()

    assert not [p for p in listed if p.startswith(("/collections/", "/kampanyalar/"))]


# --- a Product's date: its own fields -----------------------------------------------


def test_a_price_change_moves_the_date(shop, owner):
    product = dress(shop)
    assert dated() == OLD

    catalog.update_product(owner, product, shelf_price="90.00")

    assert dated() == today()


@pytest.mark.parametrize(
    "field",
    ["title", "description", "brand", "category", "fit_note", "size_guide"],
)
def test_editing_what_the_page_says_moves_the_date(shop, owner, field):
    product = dress(shop)
    value = {
        "title": "Yeni elbise",
        "description": "Keten.",
        "brand": catalog.create_brand("Aura"),
        "category": shop.ayakkabi,
        "fit_note": "Dar kalıp.",
        "size_guide": "S: 36",
    }[field]

    catalog.update_product(owner, product, **{field: value})

    assert dated() == today()


def test_saving_the_same_values_or_an_unseen_one_leaves_the_date(shop, owner):
    brand = catalog.create_brand("Aura")
    product = dress(shop, brand=brand)

    catalog.update_product(
        owner,
        product,
        title="Elbise",
        description="",
        brand=brand,
        category=shop.elbise,
        shelf_price="100",
        old_price=None,
        cost_price="40.00",
        fit_note="",
        size_guide="",
    )

    assert dated() == OLD


def test_attribute_values_move_the_date_only_when_they_change(shop, owner):
    product = dress(shop)
    fabric = attributes.create(
        owner,
        product.product_class_id,
        name="Astar",
        kind="text",
    )
    values = [attributes.ValueInput(fabric["id"], text="Pamuk")]

    attributes.set_values(product, values)
    assert dated() == today()

    backdate(product)
    attributes.set_values(product, values)
    assert dated() == OLD


def test_publishing_dates_the_product_and_publishing_it_again_does_not(shop, owner):
    product = dress(shop, status=ProductStatus.DRAFT)
    media.process(media.upload(owner, product, make_file()).pk)
    backdate(product)

    catalog.set_status(product, ProductStatus.PUBLISHED)
    assert dated() == today()

    backdate(product)
    catalog.set_status(product, ProductStatus.PUBLISHED)
    assert dated() == OLD


# --- Variants ------------------------------------------------------------------------


def test_adding_and_deleting_a_variant_move_the_date(shop, owner):
    product = dress(shop)

    added = catalog.create_variant(product, colour=shop.red, size="M", stock=1)
    assert dated() == today()

    backdate(product)
    catalog.delete_variant(owner, added)
    assert dated() == today()


@pytest.mark.parametrize(
    "change",
    [{"price_override": "80.00"}, {"sku": "YENI-1"}, {"barcode": "8690000000012"}],
)
def test_editing_a_variant_moves_the_date(shop, owner, change):
    product = dress(shop)

    catalog.update_variant(owner, product.children.get(), **change)

    assert dated() == today()


def test_saving_a_variant_unchanged_leaves_the_date(shop, owner):
    product = dress(shop)
    variant = product.children.get()

    catalog.update_variant(
        owner,
        variant,
        sku=variant.variant_profile.sku,
        barcode="",
        price_override=None,
    )

    assert dated() == OLD


# --- Photos --------------------------------------------------------------------------


def test_a_photo_moves_the_date_once_it_is_ready_to_be_seen(shop, owner):
    product = dress(shop)

    photo = media.upload(owner, product, make_file())
    assert dated() == OLD  # still processing: the page does not show it

    media.process(photo.pk)
    assert dated() == today()


def photos(owner, product):
    made = [media.upload(owner, product, make_file()) for _ in range(2)]
    for photo in made:
        media.process(photo.pk)
        photo.refresh_from_db()
    backdate(product)
    return made


@pytest.mark.parametrize(
    "edit",
    [
        lambda owner, product, a, b: media.update(owner, b, alt_text="Arkadan"),
        lambda owner, product, a, b: media.update(owner, b, is_primary=True),
        lambda owner, product, a, b: media.reorder(owner, product, [b.pk, a.pk]),
        lambda owner, product, a, b: media.delete(owner, b),
    ],
    ids=["alt-text", "primary", "order", "delete"],
)
def test_changing_the_photos_shown_moves_the_date(shop, owner, edit):
    product = dress(shop)
    first, second = photos(owner, product)

    edit(owner, product, first, second)

    assert dated() == today()


def test_photo_work_a_visitor_cannot_see_leaves_the_date(shop, owner):
    product = dress(shop)
    first, second = photos(owner, product)
    waiting = media.upload(owner, product, make_file())

    media.update(owner, first, alt_text="", is_primary=True)
    media.reorder(owner, product, [first.pk, second.pk, waiting.pk])
    media.delete(owner, waiting)
    # An older photo without its full-width copy, as the one-off command finds them.
    ProductPhoto.objects.filter(pk=first.pk).update(
        derivatives=[d for d in first.derivatives if d["width"] != first.width],
    )
    assert media.add_full_width_copies() == (1, [])

    assert dated() == OLD
