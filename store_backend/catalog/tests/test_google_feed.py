"""The Google Product feed: one entry per Variant of every published Product."""

from __future__ import annotations

from xml.etree import ElementTree as ET

import pytest
from oscar.apps.catalogue.models import Product
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.models import Campaign
from store_backend.catalog.models import CategoryProfile
from store_backend.catalog.models import Option
from store_backend.catalog.models import ProductClassProfile
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.catalog.models import VariantProfile
from store_backend.catalog.tests.conftest import add_ready_photo
from store_backend.services import catalog
from store_backend.services import google_feed
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

URL = "/feeds/google.xml"
G = "{http://base.google.com/ns/1.0}"


def make_product(title="Elbise", variants=(), *, photo=True, klass="Giyim", **fields):
    """A published Product that is complete enough for the feed, with the given
    (colour, size, stock) Variants. `fields` override what it is made with."""
    options = {
        "brand": catalog.create_brand(f"Marka {title}"),
        "gender": "female",
        "age_group": "adult",
        "description": "Güzel bir elbise.",
        "shelf_price": "100.00",
        **fields,
    }
    product = catalog.create_product(
        title=title,
        product_class=ProductClass.objects.get(name=klass),
        category=catalog.create_category(f"Kat {title}"),
        **options,
    )
    made = [
        catalog.create_variant(product, colour=colour, size=size, stock=stock)
        for colour, size, stock in variants
    ]
    if photo:
        add_ready_photo(product)
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
    )
    return product, made


def items(client):
    response = client.get(URL)
    assert response.status_code == 200  # noqa: PLR2004
    root = ET.fromstring(response.content)  # noqa: S314
    return [parsed(item) for item in root.iter("item")]


REPEATED = {"additional_image_link"}


def parsed(item):
    entry = {}
    for child in item:
        name = child.tag.removeprefix(G)
        if name in REPEATED:
            entry.setdefault(name, []).append(child.text)
        else:
            entry[name] = child.text
    return entry


def test_each_variant_is_one_entry_with_its_own_id_grouped_by_product(client):
    black = catalog.create_colour("Siyah", "#000000")
    _, made = make_product(variants=[(black, "M", 3), (black, "L", 2)])
    entries = items(client)
    assert len(entries) == len(made)
    ids = {e["id"] for e in entries}
    skus = {v.variant_profile.sku for v in made}
    assert len(ids) == len(made)
    assert not ids & skus
    assert {e["item_group_id"] for e in entries} == {entries[0]["item_group_id"]}
    assert entries[0]["item_group_id"] not in ids
    assert VariantProfile.objects.filter(feed_id__in=ids).count() == len(made)


def one(client):
    (entry,) = items(client)
    return entry


def test_an_entry_describes_its_variant_for_google(client, settings):
    settings.STOREFRONT_URL = "https://aura.example/"
    settings.MEDIA_URL = "/media/"  # as in production; the test default is a host
    red = catalog.create_colour("Kırmızı", "#FF0000")
    make_product(
        "Yazlık Elbise",
        [(red, "M", 3)],
        description="**Hafif** kumaş\n\n- pamuk\n- [bakım](/bakim)",
    )
    entry = one(client)
    assert entry["title"] == "Yazlık Elbise - Kırmızı, M"
    assert entry["description"] == "Hafif kumaş\n\n- pamuk\n- bakım"
    renk = Option.objects.get(name="Renk")
    beden = Option.objects.get(name="Beden")
    assert entry["link"] == (
        f"https://aura.example/urun/yazlik-elbise"
        f"?o{renk.pk}={renk.values.get(name='Kırmızı').pk}"
        f"&o{beden.pk}={beden.values.get(name='M').pk}"
    )
    assert entry["image_link"] == "https://aura.example/media/products/test.jpg"
    assert entry["availability"] == "in_stock"
    assert entry["brand"] == "Marka Yazlık Elbise"
    assert entry["condition"] == "new"
    assert entry["color"] == "Kırmızı"
    assert entry["size"] == "M"
    assert entry["gender"] == "female"
    assert entry["age_group"] == "adult"
    assert "shipping" not in entry


def test_a_sold_out_variant_is_out_of_stock(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    make_product(variants=[(red, "M", 0)])
    assert one(client)["availability"] == "out_of_stock"


def test_a_one_size_variant_sends_no_size(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product = catalog.create_product(
        title="Çanta",
        product_class=ProductClass.objects.get(name="Aksesuar"),
        category=catalog.create_category("Çantalar"),
        shelf_price="100.00",
        brand=catalog.create_brand("Aura"),
        gender="unisex",
        age_group="adult",
        description="Çanta.",
    )
    catalog.create_variant(product, colour=red, size="Tek Ebat", stock=1)
    add_ready_photo(product)
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
    )
    entry = one(client)
    assert "size" not in entry
    assert entry["color"] == "Kırmızı"
    assert "one_size" not in entry.values()


def test_a_google_category_is_sent_when_the_category_has_one(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, _ = make_product(variants=[(red, "M", 1)])
    assert "google_product_category" not in one(client)
    CategoryProfile.objects.filter(category__productcategory__product=product).update(
        google_category_id=2271,
    )
    assert one(client)["google_product_category"] == "2271"


# --- price --------------------------------------------------------------------


def campaign(percentage, *products):
    made = Campaign.objects.create(name=f"-{percentage}", percentage=percentage)
    made.products.set(products)


def test_the_price_is_the_shelf_price_and_an_old_price_is_never_sent(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    make_product(variants=[(red, "M", 1)], shelf_price="100.00", old_price="150.00")
    entry = one(client)
    assert entry["price"] == "100.00 TRY"
    assert "sale_price" not in entry
    assert "old_price" not in entry


def test_a_variant_with_its_own_price_sends_that_price(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    _, (variant,) = make_product(variants=[(red, "M", 1)])
    VariantProfile.objects.filter(product=variant).update(price_override="120.00")
    assert one(client)["price"] == "120.00 TRY"


def test_a_campaign_price_is_the_sale_price(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, _ = make_product(variants=[(red, "M", 1)], shelf_price="199.90")
    campaign(20, product)
    entry = one(client)
    assert entry["price"] == "199.90 TRY"
    assert entry["sale_price"] == "159.92 TRY"


# --- identifiers --------------------------------------------------------------


def with_barcode(client, barcode):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    _, (variant,) = make_product(variants=[(red, "M", 1)])
    VariantProfile.objects.filter(product=variant).update(barcode=barcode)
    return one(client)


@pytest.mark.parametrize(
    "barcode",
    ["036000291452", "4006381333931", "10012345678902"],  # UPC-12, EAN-13, ITF-14
)
def test_a_valid_gtin_is_sent(client, barcode):
    entry = with_barcode(client, barcode)
    assert entry["gtin"] == barcode
    assert "identifier_exists" not in entry


@pytest.mark.parametrize(
    "barcode",
    [
        None,
        "4006381333930",  # fails its check digit
        "20123451",  # a valid GTIN-8 for use inside a shop
        "2000000000008",  # valid, but Google rejects the prefix 2
        "0400000000008",  # and 04
        "9800000000007",  # and 98
        "ABC",
    ],
)
def test_without_a_sendable_gtin_the_entry_says_it_has_no_identifier(client, barcode):
    entry = with_barcode(client, barcode)
    assert "gtin" not in entry
    assert entry["identifier_exists"] == "no"


# --- text limits --------------------------------------------------------------


def test_a_long_title_is_cut_to_what_google_takes(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, _ = make_product("Uzun", [(red, "M", 1)])
    Product.objects.filter(pk=product.pk).update(title="A" * 200)
    assert len(one(client)["title"]) == 150  # noqa: PLR2004


# --- who is left out ----------------------------------------------------------


def listed_titles(client):
    """The Products in the feed, by name (each title also names its Variant)."""
    return {e["title"].split(" - ")[0] for e in items(client)}


def test_only_published_products_are_in_the_feed(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    for title, status in [
        ("Yayında", ProductStatus.PUBLISHED),
        ("Taslak", ProductStatus.DRAFT),
        ("Arşiv", ProductStatus.ARCHIVED),
    ]:
        product, _ = make_product(title, [(red, "M", 1)])
        ProductProfile.objects.filter(product=product).update(status=status)
    assert listed_titles(client) == {"Yayında"}


INCOMPLETE = [
    ("no_brand", {"brand": None}),
    ("no_description", {"description": ""}),
    ("no_gender", {"gender": None}),
    ("no_age_group", {"age_group": None}),
    ("no_image", {"photo": False}),
]


INCOMPLETE_IDS = [reason for reason, _ in INCOMPLETE]


@pytest.mark.parametrize(("reason", "fields"), INCOMPLETE, ids=INCOMPLETE_IDS)
def test_an_incomplete_product_is_left_out_with_its_reason(client, reason, fields):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    complete, _ = make_product("Tam", [(red, "M", 1)])
    incomplete, _ = make_product("Eksik", [(red, "L", 1)], **fields)
    assert listed_titles(client) == {"Tam"}
    assert google_feed.left_out() == {incomplete.pk: [reason]}
    assert complete.pk not in google_feed.left_out()


def test_a_photo_still_processing_is_no_image(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, _ = make_product(variants=[(red, "M", 1)])
    ProductPhoto.objects.filter(product=product).update(
        status=ProductPhoto.Status.PROCESSING,
    )
    assert items(client) == []
    assert google_feed.left_out() == {product.pk: ["no_image"]}


def test_the_product_class_default_fills_in_gender_and_age_group(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    klass = ProductClass.objects.get(name="Giyim")
    ProductClassProfile.objects.filter(product_class=klass).update(
        default_gender="female",
        default_age_group="adult",
    )
    make_product(variants=[(red, "M", 1)], gender=None, age_group=None)
    entry = one(client)
    assert (entry["gender"], entry["age_group"]) == ("female", "adult")


def test_every_reason_is_listed(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, _ = make_product(
        variants=[(red, "M", 1)],
        photo=False,
        brand=None,
        description="",
    )
    assert google_feed.left_out() == {
        product.pk: ["no_brand", "no_image", "no_description"],
    }


# --- IDs and size -------------------------------------------------------------


def test_a_feed_id_survives_a_new_sku_and_is_not_reused(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, (variant,) = make_product(variants=[(red, "M", 1)])
    first = one(client)["id"]

    catalog.update_variant(staff_member("Staff"), variant, sku="YENI-SKU")
    assert one(client)["id"] == first

    spare = catalog.create_variant(product, colour=red, size="L", stock=1)
    catalog.delete_variant(staff_member("Staff"), variant)
    catalog.create_variant(product, colour=red, size="M", stock=1)
    ids = {e["id"] for e in items(client)}
    assert first not in ids
    assert len(ids) == 2  # noqa: PLR2004
    assert spare.variant_profile.feed_id in ids


def test_the_whole_catalogue_takes_a_few_queries_not_one_per_product(
    client,
    django_assert_max_num_queries,
):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    for n in range(12):
        make_product(f"Ürün {n}", [(red, "M", 1), (red, "L", 1)])
    with django_assert_max_num_queries(20):
        assert len(items(client)) == 24  # noqa: PLR2004


# --- photos -------------------------------------------------------------------


def photo(product, name, *, colour=None, primary=False, order=1):
    ProductPhoto.objects.create(
        product=product,
        colour=colour,
        original=f"products/{name}.jpg",
        derivatives=[
            {"width": 400, "name": f"products/{name}-400.webp"},
            {"width": 1200, "name": f"products/{name}-1200.webp"},
        ],
        width=2000,
        height=2000,
        status=ProductPhoto.Status.READY,
        is_primary=primary,
        sort_order=order,
    )


def test_a_variant_gets_its_colours_photo_first_then_the_rest_as_extra_images(
    client,
    settings,
):
    settings.STOREFRONT_URL = "https://aura.example"
    settings.MEDIA_URL = "/media/"
    red = catalog.create_colour("Kırmızı", "#FF0000")
    blue = catalog.create_colour("Mavi", "#0000FF")
    product, _ = make_product(variants=[(red, "M", 1)], photo=False)
    photo(product, "general", primary=True, order=1)
    photo(product, "blue", colour=blue, order=2)
    photo(product, "red", colour=red, order=3)
    entry = one(client)
    assert entry["image_link"] == "https://aura.example/media/products/red-1200.webp"
    assert entry["additional_image_link"] == [
        "https://aura.example/media/products/general-1200.webp",
    ]


def test_a_colour_without_its_own_photo_uses_the_shared_one_and_otherwise_any(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    blue = catalog.create_colour("Mavi", "#0000FF")
    product, _ = make_product(variants=[(red, "M", 1)], photo=False)
    photo(product, "blue", colour=blue, primary=True)
    assert one(client)["image_link"].endswith("/products/blue-1200.webp")


def test_a_character_xml_cannot_hold_does_not_break_the_whole_feed(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    make_product(
        variants=[(red, "M", 1)],
        description="Hafif\x0b kumaş & pamuk < 5 > 3",
    )
    assert one(client)["description"] == "Hafif kumaş & pamuk < 5 > 3"


def test_google_takes_at_most_ten_extra_images(client):
    red = catalog.create_colour("Kırmızı", "#FF0000")
    product, _ = make_product(variants=[(red, "M", 1)], photo=False)
    for n in range(13):
        photo(product, f"p{n}", primary=n == 0, order=n)
    assert len(one(client)["additional_image_link"]) == 10  # noqa: PLR2004
