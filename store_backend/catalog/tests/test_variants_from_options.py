"""Variants are made from the class's Options (store-infra#352): one value of each,
unique per Product, never a deactivated one; the old colour and size are only filled
when the class has such an Option."""

# ruff: noqa: PLR2004
from __future__ import annotations

from http import HTTPStatus

import pytest
from oscar.apps.catalogue.models import ProductClass

from store_backend.api.errors import ConflictError
from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionMeaning
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import ProductClassProfile
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.catalog.models import VariantOptionValue
from store_backend.catalog.tests.conftest import add_ready_photo
from store_backend.catalog.tests.test_media import make_file
from store_backend.services import catalog
from store_backend.services import media
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

BASE = "/api/admin"


@pytest.fixture
def staff_api(api_for):
    return api_for(staff_member("Staff"))


def make_class(name, *options):
    """A class with these (Option, changes_photos) picks, in order."""
    klass = ProductClass.objects.create(name=name)
    ProductClassProfile.objects.create(
        product_class=klass,
        size_scheme="one_size",
        default_kdv_rate="10.00",
    )
    # Saving a class profile picks Renk and a size Option by itself (the old size
    # scheme, until store-infra#353); these tests choose their own.
    ClassOption.objects.filter(product_class=klass).delete()
    for position, (option, photos) in enumerate(options):
        ClassOption.objects.create(
            product_class=klass,
            option=option,
            position=position,
            changes_photos=photos,
        )
    return klass


def make_option(name, meaning, *values):
    option = Option.objects.create(name=name, meaning=meaning)
    made = [
        OptionValue.objects.create(
            option=option,
            name=value,
            code=value[:3].upper(),
            sort_order=i,
        )
        for i, value in enumerate(values)
    ]
    return option, made


def make_product(klass, title="Ürün"):
    return catalog.create_product(
        title=title,
        product_class=klass,
        category=catalog.create_category(f"Kat {title} {klass.name}"),
        shelf_price="100.00",
    )


@pytest.fixture
def fabric():
    return make_option("Kumaş", OptionMeaning.MATERIAL, "Pamuk", "Keten", "İpek")


@pytest.fixture
def pattern():
    return make_option("Desen", OptionMeaning.PATTERN, "Düz", "Çizgili")


@pytest.fixture
def renk():
    option, values = make_option("Renk", OptionMeaning.COLOUR, "Siyah", "Kırmızı")
    for value in values:
        catalog.create_colour(value.name, "#111111", code=value.code)
    return option, values


@pytest.fixture
def beden():
    return make_option("Beden", OptionMeaning.SIZE, "S", "M", "L")


def values_of(variant):
    return {
        v.option.name: v.value.name
        for v in variant.variant_profile.option_values.select_related(
            "option",
            "value",
        )
    }


def test_a_variant_takes_a_value_of_every_option_of_its_class(renk, beden):
    klass = make_class("Giysi", (renk[0], True), (beden[0], False))
    product = make_product(klass)

    variant = catalog.create_variant_from_values(
        product,
        value_ids=[beden[1][1].pk, renk[1][0].pk],  # the order sent does not matter
        stock=4,
    )

    assert values_of(variant) == {"Renk": "Siyah", "Beden": "M"}
    profile = variant.variant_profile
    assert profile.sku == f"AUR-{product.pk:06d}-SIY-M"
    # A colour and a size Option still fill the old columns.
    assert (profile.colour.name, profile.size) == ("Siyah", "M")


def test_a_class_without_a_colour_option_leaves_the_old_colour_empty(fabric):
    product = make_product(make_class("Kumaşlı", (fabric[0], False)))

    variant = catalog.create_variant_from_values(
        product,
        value_ids=[fabric[1][1].pk],
    )

    profile = variant.variant_profile
    assert profile.colour is None
    assert profile.size == ""
    assert profile.sku == f"AUR-{product.pk:06d}-KET"


def test_two_fabrics_of_one_colour_are_two_variants(renk, fabric):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))

    for value in fabric[1][:2]:
        catalog.create_variant_from_values(
            product,
            value_ids=[renk[1][0].pk, value.pk],
        )

    assert product.children.count() == 2


def test_the_same_values_twice_are_refused(renk, fabric):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))
    ids = [renk[1][0].pk, fabric[1][0].pk]
    catalog.create_variant_from_values(product, value_ids=ids)

    with pytest.raises(ConflictError) as raised:
        catalog.create_variant_from_values(product, value_ids=ids)

    assert raised.value.code == "variant_exists"


def test_the_same_values_on_another_product_are_fine(fabric):
    klass = make_class("Kumaşlı", (fabric[0], False))
    for title in ("A", "B"):
        catalog.create_variant_from_values(
            make_product(klass, title),
            value_ids=[fabric[1][0].pk],
        )


@pytest.mark.parametrize(
    "pick",
    [
        lambda renk, fabric: [renk[1][0].pk],  # no fabric
        lambda renk, fabric: [renk[1][0].pk, renk[1][1].pk, fabric[1][0].pk],  # two
        lambda renk, fabric: [fabric[1][0].pk],  # no colour
        lambda renk, fabric: [renk[1][0].pk, fabric[1][0].pk, 999999],  # unknown
        lambda renk, fabric: [],
    ],
)
def test_every_option_needs_exactly_one_value(renk, fabric, pick):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))

    with pytest.raises(UnprocessableError):
        catalog.create_variant_from_values(product, value_ids=pick(renk, fabric))

    assert product.children.count() == 0


def test_a_value_of_an_option_the_class_does_not_have_is_refused(fabric, pattern):
    product = make_product(make_class("Kumaşlı", (fabric[0], False)))

    with pytest.raises(UnprocessableError):
        catalog.create_variant_from_values(
            product,
            value_ids=[fabric[1][0].pk, pattern[1][0].pk],
        )


def test_a_deactivated_value_cannot_be_used(fabric):
    product = make_product(make_class("Kumaşlı", (fabric[0], False)))
    OptionValue.objects.filter(pk=fabric[1][0].pk).update(is_active=False)

    with pytest.raises(UnprocessableError):
        catalog.create_variant_from_values(product, value_ids=[fabric[1][0].pk])


def test_a_class_with_no_options_has_one_variant(fabric):
    product = make_product(make_class("Sade"))

    variant = catalog.create_variant_from_values(product, value_ids=[])

    assert values_of(variant) == {}
    with pytest.raises(ConflictError):
        catalog.create_variant_from_values(product, value_ids=[])


def test_saving_the_variant_again_keeps_its_values(renk, fabric):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))
    variant = catalog.create_variant_from_values(
        product,
        value_ids=[renk[1][1].pk, fabric[1][2].pk],
    )

    profile = variant.variant_profile
    profile.barcode = "4006381333931"
    profile.save()

    assert values_of(variant) == {"Renk": "Kırmızı", "Kumaş": "İpek"}


def test_a_renamed_value_leaves_the_sku_alone(fabric):
    product = make_product(make_class("Kumaşlı", (fabric[0], False)))
    variant = catalog.create_variant_from_values(product, value_ids=[fabric[1][0].pk])
    before = variant.variant_profile.sku

    OptionValue.objects.filter(pk=fabric[1][0].pk).update(name="Süprem")

    variant.variant_profile.refresh_from_db()
    assert variant.variant_profile.sku == before


# --- the generator --------------------------------------------------------------


def test_one_option_makes_one_variant_per_value(fabric):
    product = make_product(make_class("Kumaşlı", (fabric[0], False)))

    created, skipped = catalog.generate_variants(
        product,
        choices={fabric[0].pk: [v.pk for v in fabric[1]]},
    )

    assert len(created) == 3
    assert skipped == []


def test_three_options_make_every_combination_and_skip_the_existing(
    renk,
    beden,
    fabric,
):
    klass = make_class(
        "Giysi",
        (renk[0], True),
        (beden[0], False),
        (fabric[0], False),
    )
    product = make_product(klass)
    choices = {
        renk[0].pk: [v.pk for v in renk[1]],
        beden[0].pk: [beden[1][0].pk, beden[1][1].pk],
        fabric[0].pk: [fabric[1][0].pk, fabric[1][1].pk],
    }

    created, skipped = catalog.generate_variants(product, choices=choices)
    assert (len(created), len(skipped)) == (8, 0)
    again, skipped = catalog.generate_variants(product, choices=choices)
    assert (len(again), len(skipped)) == (0, 8)
    assert {values_of(v)["Kumaş"] for v in created} == {"Pamuk", "Keten"}
    # Each skipped combination names its values in the class's order.
    assert [v.option.name for v in skipped[0]] == ["Renk", "Beden", "Kumaş"]


def test_the_generator_refuses_a_missing_option_and_makes_nothing(renk, fabric):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))

    with pytest.raises(UnprocessableError):
        catalog.generate_variants(product, choices={renk[0].pk: [renk[1][0].pk]})

    assert product.children.count() == 0


def test_the_generator_refuses_a_deactivated_value_and_makes_nothing(renk, fabric):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))
    OptionValue.objects.filter(pk=fabric[1][1].pk).update(is_active=False)

    with pytest.raises(UnprocessableError):
        catalog.generate_variants(
            product,
            choices={
                renk[0].pk: [renk[1][0].pk],
                fabric[0].pk: [fabric[1][0].pk, fabric[1][1].pk],
            },
        )

    assert product.children.count() == 0


def test_the_generator_refuses_more_than_500_variants():
    sizes = make_option("Beden", OptionMeaning.SIZE, *[f"S{i}" for i in range(10)])
    sorts = make_option("Çeşit", "", *[f"C{i}" for i in range(10)])
    shades = make_option("Ton", "", *[f"T{i}" for i in range(6)])
    product = make_product(
        make_class("Büyük", (sizes[0], False), (sorts[0], False), (shades[0], False)),
    )

    with pytest.raises(UnprocessableError):
        catalog.generate_variants(
            product,
            choices={o.pk: [v.pk for v in vs] for o, vs in (sizes, sorts, shades)},
        )

    assert product.children.count() == 0


# --- the API ------------------------------------------------------------------


def test_the_api_creates_a_variant_from_value_ids(staff_api, renk, fabric):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))

    response = staff_api.post(
        f"{BASE}/products/{product.pk}/variants",
        {"value_ids": [renk[1][0].pk, fabric[1][0].pk], "stock": 3},
    )

    assert response.status_code == HTTPStatus.CREATED, response.content
    body = response.json()
    assert [(o["name"], o["value"]) for o in body["options"]] == [
        ("Renk", "Siyah"),
        ("Kumaş", "Pamuk"),
    ]
    assert body["colour"]["name"] == "Siyah"
    assert body["stock"]["on_hand"] == 3


def test_the_api_generates_by_option_and_names_what_it_skipped(
    staff_api,
    renk,
    fabric,
):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))
    body = {
        "choices": [
            {"option_id": renk[0].pk, "value_ids": [renk[1][0].pk]},
            {"option_id": fabric[0].pk, "value_ids": [fabric[1][0].pk]},
        ],
    }
    staff_api.post(f"{BASE}/products/{product.pk}/variants/generate", body)

    second = staff_api.post(f"{BASE}/products/{product.pk}/variants/generate", body)

    assert second.status_code == HTTPStatus.CREATED
    skipped = second.json()["skipped"]
    assert [[o["value"] for o in s["options"]] for s in skipped] == [["Siyah", "Pamuk"]]


def test_the_product_payload_lists_the_classes_options_and_variants_values(
    staff_api,
    renk,
    fabric,
):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))
    catalog.create_variant_from_values(
        product,
        value_ids=[renk[1][0].pk, fabric[1][0].pk],
    )

    body = staff_api.get(f"{BASE}/products/{product.pk}").json()

    options = body["product_class"]["options"]
    assert [(o["name"], o["changes_photos"]) for o in options] == [
        ("Renk", True),
        ("Kumaş", False),
    ]
    assert [v["name"] for v in options[1]["values"]] == ["Pamuk", "Keten", "İpek"]
    assert [o["value"] for o in body["variants"][0]["options"]] == ["Siyah", "Pamuk"]


# --- Photos ----------------------------------------------------------------------


def test_a_photo_is_tagged_with_a_value_of_the_photo_changing_option(renk, fabric):
    klass = make_class("Giysi", (renk[0], True), (fabric[0], False))
    product = make_product(klass)

    photo = media.upload(
        staff_member("Staff"),
        product,
        make_file(),
        option_value=renk[1][1],
    )

    assert photo.option_value == renk[1][1]
    assert photo.colour.code == renk[1][1].code  # the old tag follows
    assert photo.effective_alt_text == "Ürün Kırmızı"


def test_a_photo_cannot_be_tagged_with_another_options_value(renk, fabric):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))

    with pytest.raises(UnprocessableError):
        media.upload(
            staff_member("Staff"),
            product,
            make_file(),
            option_value=fabric[1][0],
        )

    assert not ProductPhoto.objects.filter(product=product).exists()


def test_a_class_without_a_photo_changing_option_takes_untagged_photos_only(fabric):
    product = make_product(make_class("Kumaşlı", (fabric[0], False)))

    with pytest.raises(UnprocessableError):
        media.upload(
            staff_member("Staff"),
            product,
            make_file(),
            option_value=fabric[1][0],
        )
    photo = media.upload(staff_member("Staff"), product, make_file())

    assert photo.option_value is None


def test_the_api_retags_a_photo_and_clears_the_tag(staff_api, renk, fabric):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))
    photo = media.upload(staff_member("Staff"), product, make_file())

    tagged = staff_api.patch(
        f"{BASE}/images/{photo.pk}",
        {"option_value_id": renk[1][0].pk},
    ).json()
    cleared = staff_api.patch(f"{BASE}/images/{photo.pk}", {"option_value_id": None})

    assert tagged["option_value"]["name"] == "Siyah"
    assert cleared.json()["option_value"] is None
    photo.refresh_from_db()
    assert photo.colour is None


def test_an_import_that_tags_by_old_colour_still_gets_a_value(renk):
    product = make_product(make_class("Giysi", (renk[0], True)))
    colour = catalog.create_colour("Mor", "#800080", code="MOR")

    photo = media.upload(staff_member("Staff"), product, make_file(), colour=colour)

    assert photo.option_value.name == "Mor"


def test_published_products_with_fabric_variants_open_on_the_storefront(
    client,
    renk,
    fabric,
):
    product = make_product(make_class("Giysi", (renk[0], True), (fabric[0], False)))
    catalog.generate_variants(
        product,
        choices={
            renk[0].pk: [renk[1][0].pk],
            fabric[0].pk: [fabric[1][0].pk, fabric[1][1].pk],
        },
        stock=2,
    )
    media.upload(staff_member("Staff"), product, make_file(), option_value=renk[1][0])
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
    )

    page = client.get(f"/api/store/products/{product.profile.slug}")

    assert page.status_code == 200
    assert len(page.json()["variants"]) == 2
    assert VariantOptionValue.objects.count() == 4


@pytest.fixture
def fabric_only_shop(fabric):
    """A published Product of a class whose only Option is Kumaş: its Variants have no
    old colour at all."""
    product = make_product(make_class("Kumaşlı", (fabric[0], False)), "Pamuklu Gömlek")
    catalog.generate_variants(
        product,
        choices={fabric[0].pk: [fabric[1][0].pk, fabric[1][1].pk]},
        stock=3,
    )
    add_ready_photo(product)
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
        shelf_price="150.00",
        brand=catalog.create_brand("Marka"),
        gender="female",
        age_group="adult",
    )
    product.description = "Gömlek."
    product.save()
    return product


def test_a_product_without_a_colour_option_lists_and_opens(client, fabric_only_shop):
    slug = fabric_only_shop.profile.slug

    listing = client.get("/api/store/products")
    page = client.get(f"/api/store/products/{slug}")

    assert listing.status_code == 200
    assert [p["slug"] for p in listing.json()["items"]] == [slug]
    assert page.status_code == 200
    assert len(page.json()["variants"]) == 2


def test_a_product_without_a_colour_option_is_in_the_feed_without_a_colour(
    client,
    fabric_only_shop,
):
    from store_backend.catalog.tests.test_google_feed import items  # noqa: PLC0415

    rows = items(client)

    assert len(rows) == 2
    assert all("color" not in row and "size" not in row for row in rows)
    assert {row["title"] for row in rows} == {"Pamuklu Gömlek"}


def test_a_product_without_a_colour_option_is_found_by_its_value(
    client,
    fabric_only_shop,
):
    page = client.get("/api/store/products", {"q": "Keten"})

    assert page.status_code == 200
