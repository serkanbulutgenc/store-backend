"""A source's colour and size mapping is carried over to Options (store-infra#354)."""

import pytest

from store_backend.shop.tests.test_static_page_migration import latest
from store_backend.shop.tests.test_static_page_migration import migrate

pytestmark = pytest.mark.django_db

BEFORE = [("store_catalog", "0048_class_options_managed")]


def test_the_old_matches_become_option_matches_and_the_paths_option_fields():
    old = migrate(BEFORE)
    option = old.get_model("store_catalog", "Option")
    value = old.get_model("store_catalog", "OptionValue")
    colour = old.get_model("store_catalog", "Colour").objects.create(
        name="Kırmızı",
        code="KRM",
        hex_code="#FF0000",
    )
    renk = option.objects.create(name="Renk", meaning="colour")
    red = value.objects.create(option=renk, name="Kırmızı", code="KRM")
    beden = option.objects.create(name="Beden", meaning="size")
    medium = value.objects.create(option=beden, name="M", code="M")
    numara = option.objects.create(name="Numara", meaning="size")
    value.objects.create(option=numara, name="38", code="38")
    source = old.get_model("store_catalog", "ImportSource").objects.create(
        name="Toptancı",
        shape="nested",
        item_path="/c/p",
        variant_path="/c/p/v",
        mapping={"title": "title", "colour": "renk", "size": "beden"},
        colour_matches={"Kızıl": colour.pk, "Gone": 99999},
        size_matches={"Medium": "M", "40": "40"},
    )

    new = migrate(latest())

    saved = new.get_model("store_catalog", "ImportSource").objects.get(pk=source.pk)
    assert saved.mapping == {
        "title": "title",
        f"option:{renk.pk}": "renk",
        f"option:{beden.pk}": "beden",
        f"option:{numara.pk}": "beden",
    }
    assert saved.option_matches == {
        str(renk.pk): {"Kızıl": red.pk},
        str(beden.pk): {"Medium": medium.pk},
    }
