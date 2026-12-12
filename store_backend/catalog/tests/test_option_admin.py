"""The Owner's Options screen and a class's Options (store-infra#353)."""

from http import HTTPStatus

import pytest
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import VariantOptionValue
from store_backend.catalog.models import VariantProfile
from store_backend.services import catalog
from store_backend.staff.models import AuditEntry
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

OPTIONS = "/api/admin/options"
CLASSES = "/api/admin/product-classes"
THREE = 3


@pytest.fixture
def owner_api(api_for):
    return api_for(staff_member("Owner"), enrol=True)


@pytest.fixture
def staff_api(api_for):
    return api_for(staff_member("Staff"))


def make_option(api, name="Renk", meaning="colour"):
    response = api.post(OPTIONS, {"name": name, "meaning": meaning})
    assert response.status_code == HTTPStatus.CREATED, response.content
    return response.json()


def make_value(api, option, name="Kırmızı", **extra):
    response = api.post(f"{OPTIONS}/{option['id']}/values", {"name": name, **extra})
    assert response.status_code == HTTPStatus.CREATED, response.content
    return response.json()


def make_class(api, options, name="Çanta"):
    response = api.post(
        CLASSES,
        {"name": name, "default_kdv_rate": "20", "options": options},
    )
    assert response.status_code == HTTPStatus.CREATED, response.content
    return response.json()


def product_in(pclass_id):
    return catalog.create_product(
        title="Urun",
        product_class=ProductClass.objects.get(pk=pclass_id),
        category=catalog.create_category(f"Kat {pclass_id}"),
        shelf_price="100.00",
    )


def audited(action):
    return AuditEntry.objects.filter(action=action).count()


# --- Options and values ------------------------------------------------------


def test_staff_may_read_options_but_not_change_them(staff_api, owner_api):
    option = make_option(owner_api)

    assert staff_api.get(OPTIONS).status_code == HTTPStatus.OK
    assert staff_api.post(OPTIONS, {"name": "X"}).status_code == HTTPStatus.FORBIDDEN
    assert (
        staff_api.patch(f"{OPTIONS}/{option['id']}", {"name": "X"}).status_code
        == HTTPStatus.FORBIDDEN
    )


def test_the_owner_creates_and_renames_an_option_and_it_is_audited(owner_api):
    option = make_option(owner_api, "Beden", "size")

    response = owner_api.patch(f"{OPTIONS}/{option['id']}", {"name": "Numara"})

    assert response.json()["name"] == "Numara"
    assert audited("option_created") == 1
    assert audited("option_edited") == 1


def test_option_names_are_unique_ignoring_case(owner_api):
    make_option(owner_api, "Renk")

    response = owner_api.post(OPTIONS, {"name": "renk", "meaning": ""})

    assert response.status_code == HTTPStatus.CONFLICT


def test_a_colour_value_has_a_swatch_and_a_code_made_from_its_name(owner_api):
    renk = make_option(owner_api)

    value = make_value(owner_api, renk, "Çiçek", hex_code="#ff00aa")

    assert (value["code"], value["hex_code"]) == ("CIC", "#FF00AA")
    assert audited("option_value_created") == 1


def test_a_swatch_is_for_colour_options_and_must_be_hex(owner_api):
    renk = make_option(owner_api)
    beden = make_option(owner_api, "Beden", "size")

    bad = owner_api.post(
        f"{OPTIONS}/{renk['id']}/values",
        {"name": "A", "hex_code": "red"},
    )
    on_size = owner_api.post(
        f"{OPTIONS}/{beden['id']}/values",
        {"name": "M", "hex_code": "#000000"},
    )

    assert bad.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert on_size.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_two_values_of_one_option_cannot_share_a_name_or_a_code(owner_api):
    beden = make_option(owner_api, "Beden", "size")
    make_value(owner_api, beden, "M", code="M")

    same_name = owner_api.post(f"{OPTIONS}/{beden['id']}/values", {"name": "m"})
    same_code = owner_api.post(
        f"{OPTIONS}/{beden['id']}/values",
        {"name": "Orta", "code": "m"},
    )

    assert same_name.status_code == HTTPStatus.CONFLICT
    assert same_code.status_code == HTTPStatus.CONFLICT


def test_values_are_reordered_and_the_list_must_be_complete(owner_api):
    beden = make_option(owner_api, "Beden", "size")
    ids = [make_value(owner_api, beden, n)["id"] for n in ("S", "M", "L")]

    ok = owner_api.put(
        f"{OPTIONS}/{beden['id']}/values/order",
        {"ids": list(reversed(ids))},
    )
    partial = owner_api.put(f"{OPTIONS}/{beden['id']}/values/order", {"ids": ids[:2]})

    assert [v["id"] for v in ok.json()["values"]] == list(reversed(ids))
    assert partial.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert audited("option_values_reordered") == 1


def _variant_with(owner_api):
    renk = make_option(owner_api)
    red = make_value(owner_api, renk, "Kırmızı", hex_code="#FF0000")
    pc = make_class(owner_api, [{"option_id": renk["id"], "changes_photos": True}])
    product = product_in(pc["id"])
    variant = catalog.create_variant_from_values(product, value_ids=[red["id"]])
    return renk, red, pc, variant


def test_a_value_in_use_cannot_be_deleted_but_can_be_deactivated(owner_api):
    _, red, _, _ = _variant_with(owner_api)

    refused = owner_api.delete(f"/api/admin/option-values/{red['id']}")
    off = owner_api.patch(f"/api/admin/option-values/{red['id']}", {"is_active": False})

    assert refused.status_code == HTTPStatus.CONFLICT
    assert refused.json()["code"] == "value_in_use"
    assert off.json()["is_active"] is False
    assert OptionValue.objects.filter(pk=red["id"]).exists()


def test_a_value_only_a_photo_uses_cannot_be_deleted_either(owner_api):
    renk, _, pc, _ = _variant_with(owner_api)
    blue = make_value(owner_api, renk, "Mavi")
    product = product_in(pc["id"])
    ProductPhoto.objects.create(
        product=product,
        option_value_id=blue["id"],
        original="a.jpg",
        width=10,
        height=10,
        status=ProductPhoto.Status.READY,
    )

    response = owner_api.delete(f"/api/admin/option-values/{blue['id']}")

    assert response.status_code == HTTPStatus.CONFLICT


def test_an_unused_value_is_deleted_and_audited(owner_api):
    renk = make_option(owner_api)
    value = make_value(owner_api, renk, "Mor")

    response = owner_api.delete(f"/api/admin/option-values/{value['id']}")

    assert response.status_code == HTTPStatus.NO_CONTENT
    assert not OptionValue.objects.filter(pk=value["id"]).exists()
    assert audited("option_value_deleted") == 1


def test_a_code_a_variant_uses_cannot_change_but_the_name_can(owner_api):
    _, red, _, _ = _variant_with(owner_api)
    url = f"/api/admin/option-values/{red['id']}"

    code = owner_api.patch(url, {"code": "RED"})
    name = owner_api.patch(url, {"name": "Koyu kırmızı"})

    assert code.status_code == HTTPStatus.CONFLICT
    assert name.json()["name"] == "Koyu kırmızı"


def test_an_option_a_class_uses_cannot_be_deleted(owner_api):
    renk = make_option(owner_api)
    make_class(owner_api, [{"option_id": renk["id"]}])

    response = owner_api.delete(f"{OPTIONS}/{renk['id']}")

    assert response.status_code == HTTPStatus.CONFLICT
    assert Option.objects.filter(pk=renk["id"]).exists()


def test_an_unused_option_is_deleted_with_its_values(owner_api):
    renk = make_option(owner_api)
    make_value(owner_api, renk, "Mor")

    response = owner_api.delete(f"{OPTIONS}/{renk['id']}")

    assert response.status_code == HTTPStatus.NO_CONTENT
    assert not Option.objects.exists()
    assert not OptionValue.objects.exists()
    assert audited("option_deleted") == 1


# --- a class's Options --------------------------------------------------------


def picks(pc_id):
    return [
        (c.option.name, c.changes_photos)
        for c in ClassOption.objects.filter(product_class_id=pc_id).order_by("position")
    ]


def test_a_class_picks_options_in_order_and_one_changes_the_photos(owner_api):
    renk = make_option(owner_api)
    beden = make_option(owner_api, "Beden", "size")

    pc = make_class(
        owner_api,
        [
            {"option_id": beden["id"]},
            {"option_id": renk["id"], "changes_photos": True},
        ],
    )

    assert picks(pc["id"]) == [("Beden", False), ("Renk", True)]
    assert [o["name"] for o in pc["options"]] == ["Beden", "Renk"]


def test_the_picks_are_replaced_while_the_class_has_no_products(owner_api):
    renk = make_option(owner_api)
    beden = make_option(owner_api, "Beden", "size")
    pc = make_class(owner_api, [{"option_id": renk["id"]}])

    response = owner_api.put(
        f"{CLASSES}/{pc['id']}/options",
        {"options": [{"option_id": beden["id"]}, {"option_id": renk["id"]}]},
    )

    assert response.status_code == HTTPStatus.OK
    assert picks(pc["id"]) == [("Beden", False), ("Renk", False)]
    assert audited("class_options_changed") == 1


@pytest.mark.parametrize(
    "case",
    ["four", "twice", "same_meaning", "two_photo", "unknown"],
)
def test_bad_picks_are_refused(owner_api, case):
    a = make_option(owner_api, "Renk", "colour")
    b = make_option(owner_api, "Desen", "pattern")
    c = make_option(owner_api, "Kumaş", "material")
    d = make_option(owner_api, "Beden", "size")
    e = make_option(owner_api, "Renk 2", "colour")
    bad = {
        "four": [{"option_id": x["id"]} for x in (a, b, c, d)],
        "twice": [{"option_id": a["id"]}, {"option_id": a["id"]}],
        "same_meaning": [{"option_id": a["id"]}, {"option_id": e["id"]}],
        "two_photo": [
            {"option_id": a["id"], "changes_photos": True},
            {"option_id": b["id"], "changes_photos": True},
        ],
        "unknown": [{"option_id": 99999}],
    }[case]
    pc = make_class(owner_api, [{"option_id": a["id"]}])

    response = owner_api.put(f"{CLASSES}/{pc['id']}/options", {"options": bad})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert picks(pc["id"]) == [("Renk", False)]


def test_three_options_are_allowed_and_blank_meanings_may_repeat(owner_api):
    x = make_option(owner_api, "A", "")
    y = make_option(owner_api, "B", "")
    z = make_option(owner_api, "C", "")

    pc = make_class(owner_api, [{"option_id": o["id"]} for o in (x, y, z)])

    assert len(pc["options"]) == THREE


def test_picks_are_locked_once_the_class_has_products(owner_api):
    renk = make_option(owner_api)
    beden = make_option(owner_api, "Beden", "size")
    pc = make_class(owner_api, [{"option_id": renk["id"]}])
    product_in(pc["id"])

    response = owner_api.put(
        f"{CLASSES}/{pc['id']}/options",
        {"options": [{"option_id": beden["id"]}]},
    )

    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "class_options_locked"
    assert picks(pc["id"]) == [("Renk", False)]


def test_only_the_owner_sets_a_classes_options(staff_api, owner_api):
    renk = make_option(owner_api)
    pc = make_class(owner_api, [])

    response = staff_api.put(
        f"{CLASSES}/{pc['id']}/options",
        {"options": [{"option_id": renk["id"]}]},
    )

    assert response.status_code == HTTPStatus.FORBIDDEN


def test_an_owners_pick_is_not_undone_by_the_colour_mirror(owner_api):
    renk = make_option(owner_api)
    pc = make_class(owner_api, [])

    catalog.create_colour("Siyah", "#000000")
    owner_api.patch(f"{CLASSES}/{pc['id']}", {"default_desi": 2})

    assert picks(pc["id"]) == []
    assert renk["id"]


def test_a_class_with_no_options_gives_each_product_one_variant(owner_api):
    pc = make_class(owner_api, [])

    product = product_in(pc["id"])

    variants = VariantProfile.objects.filter(parent=product)
    assert variants.count() == 1
    assert not VariantOptionValue.objects.filter(variant__parent=product).exists()
    assert variants.get().sku == f"AUR-{product.pk:06d}"


def test_a_class_with_options_makes_no_variant_by_itself(owner_api):
    renk = make_option(owner_api)
    pc = make_class(owner_api, [{"option_id": renk["id"]}])

    product = product_in(pc["id"])

    assert not VariantProfile.objects.filter(parent=product).exists()
