"""Today's Colours, sizes and Variants are converted to Options (store-infra#347)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.services import catalog

pytestmark = pytest.mark.django_db

BEFORE = [("store_catalog", "0044_drop_supplier_and_fetch_hours")]


def migrate(targets):
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    MigrationExecutor(connection).migrate(targets)


def leaf():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


def sell(class_name, colour, size):
    """A Product of this class with one Variant; returns the Variant."""
    product = catalog.create_product(
        title=f"{class_name} {colour.name} {size}",
        product_class=ProductClass.objects.get(name=class_name),
        category=catalog.create_category(f"{class_name} {colour.name} {size}"),
        shelf_price="100.00",
    )
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
    )
    return catalog.create_variant(product, colour=colour, size=size, stock=3)


@pytest.fixture
def old_data():
    """A store as the release before this one left it, migrated forward again."""
    black = catalog.create_colour("Siyah", "#000000")
    red = catalog.create_colour("Kırmızı", "#C0392B", code="KRM")
    blue = catalog.create_colour("Mavi", "#0000FF")
    catalog.update_colour(blue, is_active=False)
    variants = {
        "dress": sell("Giyim", black, "M"),
        "boot": sell("Ayakkabı", red, "38"),
        "bra": sell("Sütyen", black, "75B"),
        "scarf": sell("Aksesuar", red, "Tek Ebat"),
    }
    photo = ProductPhoto.objects.create(
        product=variants["dress"].parent,
        colour=red,
        original="x.jpg",
        width=1,
        height=1,
    )
    migrate(BEFORE)  # drops the new tables, and with them what the app wrote
    migrate(leaf())
    return {"variants": variants, "photo": photo, "red": red}


def test_options_are_made_with_their_whole_size_lists(old_data):
    from store_backend.catalog.models import Option  # noqa: PLC0415

    options = {o.name: o for o in Option.objects.all()}

    assert set(options) == {"Renk", "Beden", "Numara", "Sütyen bedeni"}
    assert options["Renk"].meaning == "colour"
    assert {options[n].meaning for n in ("Beden", "Numara", "Sütyen bedeni")} == {
        "size",
    }
    names = lambda n: [v.name for v in options[n].values.order_by("sort_order")]  # noqa: E731
    assert names("Beden") == ["XS", "S", "M", "L", "XL", "XXL"]
    assert names("Numara") == [str(n) for n in range(35, 43)]
    assert len(names("Sütyen bedeni")) == 28  # noqa: PLR2004
    assert options["Beden"].values.get(name="XL").code == "XL"
    assert names("Renk") == ["Kırmızı", "Mavi", "Siyah"]
    red = options["Renk"].values.get(name="Kırmızı")
    assert (red.code, red.hex_code, red.is_active) == ("KRM", "#C0392B", True)
    assert options["Renk"].values.get(name="Mavi").is_active is False


def picks(class_name):
    from store_backend.catalog.models import ClassOption  # noqa: PLC0415

    return [
        (c.option.name, c.changes_photos)
        for c in ClassOption.objects.filter(product_class__name=class_name)
    ]


def test_each_class_gets_colour_then_its_size_option(old_data):
    assert picks("Giyim") == [("Renk", True), ("Beden", False)]
    assert picks("İç Giyim") == [("Renk", True), ("Beden", False)]
    assert picks("Ayakkabı") == [("Renk", True), ("Numara", False)]
    assert picks("Sütyen") == [("Renk", True), ("Sütyen bedeni", False)]
    assert picks("Aksesuar") == [("Renk", True)]


def values_of(variant):
    return {
        v.option.name: v.value.name
        for v in variant.variant_profile.option_values.select_related(
            "option",
            "value",
        )
    }


def test_variants_have_one_value_per_option_of_their_class(old_data):
    v = old_data["variants"]

    assert values_of(v["dress"]) == {"Renk": "Siyah", "Beden": "M"}
    assert values_of(v["boot"]) == {"Renk": "Kırmızı", "Numara": "38"}
    assert values_of(v["bra"]) == {"Renk": "Siyah", "Sütyen bedeni": "75B"}
    assert values_of(v["scarf"]) == {"Renk": "Kırmızı"}


def test_variant_identity_is_untouched(old_data):
    from store_backend.catalog.models import VariantProfile  # noqa: PLC0415

    scarf = old_data["variants"]["scarf"].variant_profile
    after = VariantProfile.objects.get(pk=scarf.pk)

    assert after.sku == scarf.sku
    assert after.feed_id == scarf.feed_id
    assert after.size == "Tek Ebat"
    assert "TEKEBAT" in after.sku


def test_photo_colour_tags_become_tags_on_renk_values(old_data):
    photo = ProductPhoto.objects.get(pk=old_data["photo"].pk)

    assert photo.option_value.name == "Kırmızı"
    assert photo.option_value.option.name == "Renk"


def test_a_new_installation_gets_no_options():
    from store_backend.catalog.models import ClassOption  # noqa: PLC0415
    from store_backend.catalog.models import Option  # noqa: PLC0415

    migrate(BEFORE)
    migrate(leaf())  # only the five seeded classes exist

    assert not Option.objects.exists()
    assert not ClassOption.objects.exists()
