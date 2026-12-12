"""The Option tables follow every write to Colours, Variants, Photos and classes
(store-infra#347), including on an installation that had no Options."""

import pytest
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Option
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.catalog.models import VariantProfile
from store_backend.services import catalog
from store_backend.services import media
from store_backend.services import options
from store_backend.services import product_classes
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner():
    return staff_member("Owner")


def product_of(class_name, title="Urun"):
    product = catalog.create_product(
        title=title,
        product_class=ProductClass.objects.get(name=class_name),
        category=catalog.create_category(f"{class_name} {title}"),
        shelf_price="100.00",
    )
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
    )
    return product


def picks(class_name):
    return [
        (c.option.name, c.changes_photos)
        for c in ClassOption.objects.filter(product_class__name=class_name)
    ]


def class_picks(product):
    return list(
        ClassOption.objects.filter(product_class=product.product_class)
        .select_related("option")
        .order_by("position"),
    )


def values_of(variant):
    return {
        v.option.name: v.value.name
        for v in variant.variant_profile.option_values.select_related(
            "option",
            "value",
        )
    }


def assert_every_variant_has_one_value_per_option_of_its_class():
    for vp in VariantProfile.objects.select_related("parent"):
        wanted = sorted(
            ClassOption.objects.filter(
                product_class_id=vp.parent.product_class_id,
            ).values_list("option__name", flat=True),
        )
        have = sorted(vp.option_values.values_list("option__name", flat=True))
        assert have == wanted, vp.sku


def test_a_new_installation_has_no_options_until_the_first_colour():
    assert not Option.objects.exists()

    catalog.create_colour("Siyah", "#000000")

    assert list(Option.objects.values_list("name", "meaning")) == [("Renk", "colour")]
    assert picks("Giyim") == [("Renk", True)]
    assert picks("Aksesuar") == [("Renk", True)]
    renk = Option.objects.get()
    black = renk.values.get()
    assert (black.name, black.code, black.hex_code, black.is_active) == (
        "Siyah",
        "SIY",
        "#000000",
        True,
    )


def test_the_first_variant_of_a_class_brings_its_size_option():
    black = catalog.create_colour("Siyah", "#000000")

    dress = catalog.create_variant(product_of("Giyim"), colour=black, size="M")
    boot = catalog.create_variant(product_of("Ayakkabı"), colour=black, size="38")
    scarf = catalog.create_variant(
        product_of("Aksesuar"),
        colour=black,
        size="Tek Ebat",
    )

    assert picks("Giyim") == [("Renk", True), ("Beden", False)]
    assert picks("Ayakkabı") == [("Renk", True), ("Numara", False)]
    assert picks("Aksesuar") == [("Renk", True)]
    assert Option.objects.get(name="Beden").values.count() == 6  # noqa: PLR2004
    assert values_of(dress) == {"Renk": "Siyah", "Beden": "M"}
    assert values_of(boot) == {"Renk": "Siyah", "Numara": "38"}
    assert values_of(scarf) == {"Renk": "Siyah"}
    assert_every_variant_has_one_value_per_option_of_its_class()


def test_generated_variants_all_have_their_values():
    red = catalog.create_colour("Kırmızı", "#C0392B")
    blue = catalog.create_colour("Mavi", "#0000FF")

    product = product_of("Giyim")
    options.sync_class(product.product_class)
    renk, beden = (p.option for p in class_picks(product))
    created, _ = catalog.generate_variants(
        product,
        choices={
            renk.pk: [options.colour_value(c).pk for c in (red, blue)],
            beden.pk: [options.size_value(beden, s).pk for s in ("S", "M")],
        },
    )

    assert len(created) == 4  # noqa: PLR2004
    assert values_of(created[1]) == {"Renk": "Kırmızı", "Beden": "M"}
    assert_every_variant_has_one_value_per_option_of_its_class()


def test_editing_and_deactivating_a_colour_updates_its_value():
    red = catalog.create_colour("Kırmızı", "#C0392B")

    catalog.update_colour(red, name="Al", hex_code="#FF0000", is_active=False)

    value = Option.objects.get(name="Renk").values.get()
    assert (value.name, value.hex_code, value.is_active) == ("Al", "#FF0000", False)
    assert value.code == "KIR"

    catalog.update_colour(red, is_active=True)

    assert Option.objects.get(name="Renk").values.get().is_active is True


def test_deleting_a_colour_removes_its_value(owner):
    red = catalog.create_colour("Kırmızı", "#C0392B")
    catalog.create_colour("Mavi", "#0000FF")

    catalog.delete_colour(owner, red)

    assert list(
        Option.objects.get(name="Renk").values.values_list("name", flat=True),
    ) == [
        "Mavi",
    ]


def test_tagging_a_photo_with_a_colour_tags_it_with_the_value(owner):
    red = catalog.create_colour("Kırmızı", "#C0392B")
    product = product_of("Giyim")
    photo = ProductPhoto.objects.create(
        product=product,
        original="a.jpg",
        width=1,
        height=1,
    )
    assert photo.option_value is None

    media.update(owner, photo, colour=red)
    assert ProductPhoto.objects.get(pk=photo.pk).option_value.name == "Kırmızı"

    media.update(owner, photo, colour=None)
    assert ProductPhoto.objects.get(pk=photo.pk).option_value is None

    tagged = ProductPhoto.objects.create(
        product=product,
        colour=red,
        original="b.jpg",
        width=1,
        height=1,
    )
    assert ProductPhoto.objects.get(pk=tagged.pk).option_value.name == "Kırmızı"


def test_a_new_class_picks_its_options_once_the_store_has_them(owner):
    catalog.create_colour("Siyah", "#000000")

    pc = product_classes.create(
        owner,
        name="Çanta",
        size_scheme="letters",
        default_kdv_rate="20",
    )
    one = product_classes.create(
        owner,
        name="Şal",
        size_scheme="one_size",
        default_kdv_rate="20",
    )

    assert picks(pc.name) == [("Renk", True), ("Beden", False)]
    assert picks(one.name) == [("Renk", True)]


def test_a_class_that_changes_its_size_scheme_swaps_its_size_option(owner):
    catalog.create_colour("Siyah", "#000000")
    pc = product_classes.create(
        owner,
        name="Çanta",
        size_scheme="letters",
        default_kdv_rate="20",
    )
    assert picks("Çanta") == [("Renk", True), ("Beden", False)]

    product_classes.update(owner, pc.pk, {"size_scheme": "shoes"})

    assert picks("Çanta") == [("Renk", True), ("Numara", False)]

    product_classes.update(owner, pc.pk, {"size_scheme": "one_size"})

    assert picks("Çanta") == [("Renk", True)]


def test_a_catalogue_import_fills_the_options_of_the_class(owner):
    from store_backend.catalog.tests.test_import import ROWS  # noqa: PLC0415
    from store_backend.catalog.tests.test_import import csv_bytes  # noqa: PLC0415
    from store_backend.services import catalog_import  # noqa: PLC0415

    catalog.create_colour("Siyah", "#000000")
    catalog.create_colour("Kırmızı", "#FF0000")
    for product_class in ProductClass.objects.all():
        options.sync_class(product_class)  # the import fills the class's Options

    catalog_import.run(owner, "stok.csv", csv_bytes(ROWS))

    assert VariantProfile.objects.count() == 3  # noqa: PLR2004
    assert_every_variant_has_one_value_per_option_of_its_class()
    assert ClassOption.objects.filter(option__name="Beden").exists()
