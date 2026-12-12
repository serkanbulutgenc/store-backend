# ruff: noqa: PLR2004
"""Import sources: a named XML origin and how its fields map to store fields."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from store_backend.catalog.models import ImportSource
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionValue
from store_backend.services import catalog
from store_backend.services import product_classes
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

URL = "/api/admin/import-sources"

NESTED_MAPPING = {
    "product_code": "@id",
    "title": "title",
    "category": "category",
    "price": "price",
    "variant_code": "@sku",
    "barcode": "barcode",
    "photos": "images/image",
}


def nested(**changes):
    body = {
        "name": "Tedarikçi A",
        "shape": "nested",
        "item_path": "/catalog/products/product",
        "variant_path": "/catalog/products/product/variants/variant",
        "mapping": dict(NESTED_MAPPING),
    }
    return {**body, **changes}


FLAT_MAPPING = {
    "title": "name",
    "category": "cat",
    "price": "price",
    "variant_code": "sku",
}


def flat(**changes):
    body = {
        "name": "Tedarikçi B",
        "shape": "flat",
        "item_path": "/rows/row",
        "group_field": "model",
        "mapping": dict(FLAT_MAPPING),
    }
    return {**body, **changes}


@pytest.fixture
def owner_api(api_for):
    return api_for(staff_member("Owner"), enrol=True)


def create(api, body):
    return api.post(URL, body)


def refused(response, key=None):
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    if key:
        assert key in str(response.json())


# --- the list of store fields -------------------------------------------------


def test_the_store_fields_say_which_are_required_for_each_shape(owner_api):
    rows = {f["key"]: f for f in owner_api.get(f"{URL}/fields").json()}
    assert rows["title"]["level"] == "product"
    assert rows["barcode"]["level"] == "variant"
    assert "colour" not in rows  # Options are mapped per Option, not as fields
    assert rows["photos"]["multiple"] is True
    assert rows["title"]["required_for"] == ["nested", "flat"]
    assert rows["product_code"]["required_for"] == ["nested"]
    assert rows["barcode"]["required_for"] == []
    for key in ("gender", "age_group", "brand", "description", "stock"):
        assert key in rows


# --- create, read, reuse --------------------------------------------------------


def test_the_owner_saves_a_nested_source_and_gets_the_same_mapping_back(owner_api):
    response = create(owner_api, nested())
    assert response.status_code == HTTPStatus.CREATED
    saved = response.json()
    again = owner_api.get(f"{URL}/{saved['id']}").json()
    assert again["mapping"] == NESTED_MAPPING
    assert again["variant_path"] == "/catalog/products/product/variants/variant"
    assert [s["name"] for s in owner_api.get(URL).json()] == ["Tedarikçi A"]


def test_the_owner_saves_a_flat_source_grouped_by_a_field(owner_api):
    response = create(owner_api, flat())
    assert response.status_code == HTTPStatus.CREATED
    assert response.json()["group_field"] == "model"
    assert response.json()["variant_path"] == ""


# --- what a saved mapping must have --------------------------------------------


@pytest.mark.parametrize("key", ["product_code", "title", "category", "price"])
@pytest.mark.parametrize("missing", ["absent", "blank"])
def test_a_nested_mapping_needs_every_required_product_field(owner_api, key, missing):
    mapping = {k: v for k, v in NESTED_MAPPING.items() if k != key}
    if missing == "blank":
        mapping[key] = "  "
    refused(create(owner_api, nested(mapping=mapping)), key)
    assert ImportSource.objects.count() == 0


@pytest.mark.parametrize("key", ["variant_code"])
def test_a_nested_mapping_needs_every_required_variant_field(owner_api, key):
    mapping = {k: v for k, v in NESTED_MAPPING.items() if k != key}
    refused(create(owner_api, nested(mapping=mapping)), key)


@pytest.mark.parametrize("key", ["title", "category", "price", "variant_code"])
def test_a_flat_mapping_needs_its_required_fields(owner_api, key):
    mapping = {k: v for k, v in FLAT_MAPPING.items() if k != key}
    refused(create(owner_api, flat(mapping=mapping)), key)


def test_a_flat_source_needs_the_field_that_groups_its_rows(owner_api):
    refused(create(owner_api, flat(group_field="")), "group_field")


def test_a_flat_source_has_no_variant_element(owner_api):
    refused(create(owner_api, flat(variant_path="/rows/row/v")), "variant_path")


def test_a_nested_source_needs_a_variant_element_inside_the_product(owner_api):
    refused(create(owner_api, nested(variant_path="")), "variant_path")
    refused(create(owner_api, nested(variant_path="/catalog/other")), "variant_path")


def test_a_product_code_is_not_needed_when_rows_are_grouped_by_a_field(owner_api):
    assert create(owner_api, flat()).status_code == HTTPStatus.CREATED


def test_an_unknown_store_field_is_refused(owner_api):
    refused(
        create(owner_api, nested(mapping={**NESTED_MAPPING, "colour2": "x"})),
        "colour2",
    )


@pytest.mark.parametrize(
    "path",
    [
        "../title",
        "/title",
        "a//b",
        "a b",
        "title/",
        "@",
        "a/@b/c",
        "a[1]",
        "a|b",
        "x" * 300,
    ],
)
def test_a_path_that_is_not_a_plain_field_path_is_refused(owner_api, path):
    refused(
        create(owner_api, nested(mapping={**NESTED_MAPPING, "title": path})),
        "title",
    )


@pytest.mark.parametrize(
    "path",
    ["title", "@id", "price/@currency", "g:price", "a/b/c"],
)
def test_attribute_prefixed_and_nested_paths_are_accepted(owner_api, path):
    body = nested(name=f"S {path}", mapping={**NESTED_MAPPING, "title": path})
    assert create(owner_api, body).status_code == HTTPStatus.CREATED


def test_an_element_path_must_be_absolute_and_plain(owner_api):
    for bad in ("", "catalog/product", "/a//b", "/a[1]", "/a/@b"):
        refused(create(owner_api, nested(item_path=bad, variant_path=f"{bad}/v")))


def test_a_name_is_needed_and_not_reused(owner_api):
    refused(create(owner_api, nested(name="  ")), "name")
    create(owner_api, nested())
    assert create(owner_api, nested()).status_code == HTTPStatus.CONFLICT


def test_an_unknown_shape_is_refused(owner_api):
    assert create(owner_api, nested(shape="other")).status_code == (
        HTTPStatus.UNPROCESSABLE_ENTITY
    )


# --- change and delete -----------------------------------------------------------


def test_the_owner_renames_and_remaps_a_source(owner_api):
    saved = create(owner_api, nested()).json()
    url = f"{URL}/{saved['id']}"
    response = owner_api.patch(
        url,
        {"name": "Yeni ad", "mapping": {**NESTED_MAPPING, "title": "name"}},
    )
    assert response.status_code == HTTPStatus.OK
    again = owner_api.get(url).json()
    assert again["name"] == "Yeni ad"
    assert again["mapping"]["title"] == "name"
    assert again["item_path"] == "/catalog/products/product"


def test_a_change_is_checked_as_a_whole_and_a_bad_one_changes_nothing(owner_api):
    saved = create(owner_api, nested()).json()
    url = f"{URL}/{saved['id']}"
    refused(owner_api.patch(url, {"shape": "flat"}), "variant_path")
    refused(owner_api.patch(url, {"shape": "flat", "variant_path": ""}), "group_field")
    refused(owner_api.patch(url, {"mapping": {"title": "t"}}))
    assert owner_api.get(url).json()["shape"] == "nested"
    assert owner_api.get(url).json()["mapping"] == NESTED_MAPPING


def test_the_owner_deletes_a_source(owner_api):
    saved = create(owner_api, nested()).json()
    assert owner_api.delete(f"{URL}/{saved['id']}").status_code == HTTPStatus.NO_CONTENT
    assert ImportSource.objects.count() == 0
    assert owner_api.get(f"{URL}/{saved['id']}").status_code == HTTPStatus.NOT_FOUND


# --- who may ----------------------------------------------------------------------


def test_staff_may_not_touch_import_sources(api_for, owner_api):
    saved = create(owner_api, nested()).json()
    staff = api_for(staff_member("Staff"), enrol=True)
    for call in (
        staff.get(URL),
        staff.get(f"{URL}/{saved['id']}"),
        staff.get(f"{URL}/fields"),
        staff.post(URL, nested(name="Başka")),
        staff.patch(f"{URL}/{saved['id']}", {"name": "x"}),
        staff.delete(f"{URL}/{saved['id']}"),
    ):
        assert call.status_code == HTTPStatus.FORBIDDEN
    assert ImportSource.objects.count() == 1


# --- matching the file's values to the store's ----------------------------------


@pytest.fixture
def store_values():
    """A Category, two Product classes, a Colour: what a source's matches point at."""
    owner = staff_member("Owner")
    clothing = product_classes.create(
        owner,
        name="Kaynak giyim",
        size_scheme="letters",
        default_kdv_rate=10,
    )
    shoes = product_classes.create(
        owner,
        name="Kaynak ayakkabı",
        size_scheme="shoes",
        default_kdv_rate=10,
    )
    dress = catalog.create_category("Elbise")
    catalog.create_colour("Kırmızı", "#FF0000")
    renk = Option.objects.get(name="Renk")
    red = renk.values.get(name="Kırmızı")
    return {
        "clothing": clothing,
        "shoes": shoes,
        "dress": dress,
        "renk": renk,
        "red": red,
    }


def test_the_owner_saves_matches_with_the_source_and_reads_them_back(
    owner_api,
    store_values,
):
    v = store_values
    saved = create(owner_api, nested()).json()
    matches = {
        "default_product_class": v["clothing"].pk,
        "category_matches": {
            "Kadın > Elbise": {"category": v["dress"].pk, "product_class": None},
            "Ayakkabı": {"category": v["dress"].pk, "product_class": v["shoes"].pk},
        },
        "option_matches": {
            str(v["renk"].pk): {"Kırmızı": v["red"].pk, "Kızıl": v["red"].pk},
        },
    }
    response = owner_api.patch(f"{URL}/{saved['id']}", matches)
    assert response.status_code == HTTPStatus.OK
    again = owner_api.get(f"{URL}/{saved['id']}").json()
    for key, value in matches.items():
        assert again[key] == value


@pytest.mark.parametrize(
    ("matches", "key"),
    [
        ({"default_product_class": 999999}, "default_product_class"),
        ({"category_matches": {"A": {"category": 999999}}}, "category_matches"),
        ({"option_matches": {"999999": {"Kırmızı": 1}}}, "option_matches"),
        ({"option_matches": {"1": {"Kırmızı": 999999}}}, "option_matches"),
        ({"option_matches": {"1": {"  ": 1}}}, "option_matches"),
    ],
)
def test_a_match_must_point_at_something_that_exists(owner_api, matches, key):
    saved = create(owner_api, nested()).json()
    refused(owner_api.patch(f"{URL}/{saved['id']}", matches), key)
    assert ImportSource.objects.get(pk=saved["id"]).option_matches == {}


def test_a_category_match_may_leave_the_class_to_the_sources_default(
    owner_api,
    store_values,
):
    saved = create(owner_api, nested()).json()
    body = {"category_matches": {"A": {"category": store_values["dress"].pk}}}
    response = owner_api.patch(f"{URL}/{saved['id']}", body)
    assert response.json()["category_matches"]["A"]["product_class"] is None


# --- stock and price rules of a source ------------------------------------------


def test_a_new_source_leaves_stock_to_the_supplier_and_takes_the_file_price(owner_api):
    saved = create(owner_api, nested()).json()
    assert saved["stock_mode"] == "theirs"
    assert saved["price_markup"] is None
    assert saved["price_round"] == 1


def test_the_owner_saves_my_stock_and_a_markup_with_rounding(owner_api):
    saved = create(owner_api, nested()).json()
    body = {"stock_mode": "mine", "price_markup": "1.35", "price_round": 5}
    assert owner_api.patch(f"{URL}/{saved['id']}", body).status_code == HTTPStatus.OK
    again = owner_api.get(f"{URL}/{saved['id']}").json()
    assert (again["stock_mode"], again["price_markup"], again["price_round"]) == (
        "mine",
        "1.35",
        5,
    )


@pytest.mark.parametrize(
    ("body", "key"),
    [
        ({"stock_mode": "dropship"}, "stock_mode"),
        ({"price_markup": "0"}, "price_markup"),
        ({"price_markup": "-1.2"}, "price_markup"),
        ({"price_markup": "21"}, "price_markup"),
        ({"price_round": 3}, "price_round"),
    ],
)
def test_stock_and_price_rules_are_checked(owner_api, body, key):
    saved = create(owner_api, nested()).json()
    refused(owner_api.patch(f"{URL}/{saved['id']}", body), key)


# --- what a re-import may overwrite -------------------------------------------------


def test_a_new_source_overwrites_cost_price_and_stock_only(owner_api):
    saved = create(owner_api, nested()).json()
    assert sorted(saved["overwrite"]) == ["cost_price", "stock"]


def test_the_owner_chooses_which_fields_a_re_import_may_overwrite(owner_api):
    saved = create(owner_api, nested()).json()
    body = {"overwrite": ["price", "title", "cost_price"]}
    assert owner_api.patch(f"{URL}/{saved['id']}", body).status_code == HTTPStatus.OK
    again = owner_api.get(f"{URL}/{saved['id']}").json()
    assert sorted(again["overwrite"]) == ["cost_price", "price", "title"]
    # Saving other things leaves the choice alone.
    owner_api.patch(f"{URL}/{saved['id']}", {"name": "Başka ad"})
    assert sorted(owner_api.get(f"{URL}/{saved['id']}").json()["overwrite"]) == [
        "cost_price",
        "price",
        "title",
    ]


def test_nothing_may_be_overwritten_when_the_list_is_empty(owner_api):
    saved = create(owner_api, nested()).json()
    owner_api.patch(f"{URL}/{saved['id']}", {"overwrite": []})
    assert owner_api.get(f"{URL}/{saved['id']}").json()["overwrite"] == []


@pytest.mark.parametrize(
    "bad",
    [["category"], ["photos"], ["barcode"], ["nope"], ["price", "x"]],
)
def test_only_the_fields_that_can_be_overwritten_are_accepted(owner_api, bad):
    saved = create(owner_api, nested()).json()
    refused(owner_api.patch(f"{URL}/{saved['id']}", {"overwrite": bad}), "overwrite")
    assert sorted(owner_api.get(f"{URL}/{saved['id']}").json()["overwrite"]) == [
        "cost_price",
        "stock",
    ]


def test_the_overwritable_fields_are_listed_with_their_labels(owner_api):
    rows = {f["key"]: f for f in owner_api.get(f"{URL}/overwritable").json()}
    assert list(rows) == [
        "cost_price",
        "price",
        "stock",
        "title",
        "description",
        "brand",
        "gender",
        "age_group",
    ]
    assert rows["cost_price"]["default"] is True
    assert rows["stock"]["default"] is True
    assert rows["price"]["default"] is False


# --- the address a source can be fetched from -----------------------------------------

FEED = "https://sup.example/export/products.xml?token=s3cr3t-token"


def test_a_new_source_has_no_address(owner_api):
    assert create(owner_api, nested()).json()["url"] == ""


@pytest.mark.parametrize(
    "url",
    [
        FEED,
        "http://sup.example/feed",
        "https://sup.example:443/feed.xml",
        "http://sup.example:80/feed.xml",
        "https://sup.example/a%20b/feed.xml?x=1&y=2",
        "https://sup.example/feed/7f3a9c1d2e.xml",  # a token in the path
        "https://93.184.216.34/feed.xml",
    ],
)
def test_the_owner_saves_an_address_with_its_own_token(owner_api, url):
    saved = create(owner_api, nested(url=url)).json()
    assert saved["url"] == url
    assert owner_api.get(f"{URL}/{saved['id']}").json()["url"] == url


@pytest.mark.parametrize(
    "url",
    [
        "ftp://sup.example/feed.xml",
        "file:///etc/passwd",
        "//sup.example/feed.xml",
        "sup.example/feed.xml",
        "https:///feed.xml",
        "https://user:pass@sup.example/feed.xml",
        "https://user@sup.example/feed.xml",
        "https://@sup.example/feed.xml",
        "https://sup.example:8080/feed.xml",
        "http://sup.example:22/feed.xml",
        "https://sup.example/fe\ned.xml",
        "https://sup.example/" + "x" * 2000,
        "http://127.0.0.1/feed.xml",
        "http://10.0.0.5/feed.xml",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/feed.xml",
    ],
)
def test_an_address_that_could_not_be_fetched_safely_is_refused(owner_api, url):
    refused(create(owner_api, nested(url=url)), "url")
    assert ImportSource.objects.count() == 0


def test_there_are_no_username_or_password_fields_only_the_address(owner_api):
    fields = {f["key"] for f in owner_api.get(f"{URL}/fields").json()}
    assert not {"username", "password", "user", "login"} & fields
    body = nested(url=FEED, username="x", password="y")  # noqa: S106
    saved = create(owner_api, body)
    assert saved.status_code == HTTPStatus.CREATED
    assert "password" not in saved.json()
    assert "username" not in saved.json()


def test_the_address_can_be_changed_and_cleared(owner_api):
    saved = create(owner_api, nested(url=FEED)).json()
    owner_api.patch(f"{URL}/{saved['id']}", {"url": "https://other.example/f.xml"})
    assert (
        owner_api.get(f"{URL}/{saved['id']}").json()["url"]
        == "https://other.example/f.xml"
    )
    owner_api.patch(f"{URL}/{saved['id']}", {"name": "Başka ad"})  # untouched by this
    assert (
        owner_api.get(f"{URL}/{saved['id']}").json()["url"]
        == "https://other.example/f.xml"
    )
    owner_api.patch(f"{URL}/{saved['id']}", {"url": "  "})
    assert owner_api.get(f"{URL}/{saved['id']}").json()["url"] == ""


def test_a_bad_address_leaves_the_saved_one_alone(owner_api):
    saved = create(owner_api, nested(url=FEED)).json()
    refused(owner_api.patch(f"{URL}/{saved['id']}", {"url": "ftp://x/y"}), "url")
    assert owner_api.get(f"{URL}/{saved['id']}").json()["url"] == FEED


def test_the_refusal_never_repeats_the_address(owner_api):
    response = create(
        owner_api,
        nested(url="https://user:s3cr3t-token@sup.example/f.xml"),
    )
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "s3cr3t-token" not in response.content.decode()


# --- the schedule of fetches ---------------------------------------------------------


def test_a_new_source_is_not_fetched_on_a_schedule(owner_api):
    saved = create(owner_api, nested(url=FEED)).json()
    assert saved["fetch_every_minutes"] is None
    assert saved["last_scheduled_at"] is None


STEPS = [5, 10, 15, 30, 45, 60, 120, 180, 240, 360, 480, 720, 1080, 1440, 2160, 2880]


@pytest.mark.parametrize("minutes", [*STEPS, None])
def test_the_owner_chooses_how_often_the_address_is_fetched(owner_api, minutes):
    saved = create(owner_api, nested(url=FEED, fetch_every_minutes=minutes))
    assert saved.status_code == HTTPStatus.CREATED
    again = owner_api.get(f"{URL}/{saved.json()['id']}").json()
    assert again["fetch_every_minutes"] == minutes


def test_a_schedule_can_be_changed_and_switched_off(owner_api):
    saved = create(owner_api, nested(url=FEED)).json()
    address = f"{URL}/{saved['id']}"
    owner_api.patch(address, {"fetch_every_minutes": 180})
    assert owner_api.get(address).json()["fetch_every_minutes"] == 180
    owner_api.patch(address, {"name": "Başka ad"})  # untouched by this
    assert owner_api.get(address).json()["fetch_every_minutes"] == 180
    owner_api.patch(address, {"fetch_every_minutes": None})
    assert owner_api.get(address).json()["fetch_every_minutes"] is None


@pytest.mark.parametrize("bad", [0, -5, 1, 4, 20, 90, 2881, 10080])
def test_only_the_listed_steps_from_five_minutes_to_two_days_are_taken(owner_api, bad):
    refused(
        create(owner_api, nested(url=FEED, fetch_every_minutes=bad)),
        "fetch_every_minutes",
    )
    assert ImportSource.objects.count() == 0


def test_a_schedule_needs_an_address(owner_api):
    refused(create(owner_api, nested(fetch_every_minutes=1440)), "fetch_every_minutes")
    saved = create(owner_api, nested()).json()
    refused(
        owner_api.patch(f"{URL}/{saved['id']}", {"fetch_every_minutes": 60}),
        "fetch_every_minutes",
    )
    assert owner_api.get(f"{URL}/{saved['id']}").json()["fetch_every_minutes"] is None


def test_clearing_the_address_switches_the_schedule_off(owner_api):
    saved = create(owner_api, nested(url=FEED, fetch_every_minutes=1440)).json()
    owner_api.patch(f"{URL}/{saved['id']}", {"url": ""})
    again = owner_api.get(f"{URL}/{saved['id']}").json()
    assert again["url"] == ""
    assert again["fetch_every_minutes"] is None


def test_clearing_the_address_while_asking_for_a_schedule_is_refused(owner_api):
    saved = create(owner_api, nested(url=FEED, fetch_every_minutes=1440)).json()
    refused(
        owner_api.patch(
            f"{URL}/{saved['id']}",
            {"url": "", "fetch_every_minutes": 1440},
        ),
        "fetch_every_minutes",
    )


def test_the_time_of_the_last_scheduled_fetch_cannot_be_set_from_outside(owner_api):
    saved = create(
        owner_api,
        nested(url=FEED, last_scheduled_at="2026-12-01T00:00:00Z"),
    ).json()
    assert saved["last_scheduled_at"] is None
    owner_api.patch(
        f"{URL}/{saved['id']}",
        {"last_scheduled_at": "2026-12-01T00:00:00Z"},
    )
    assert ImportSource.objects.get().last_scheduled_at is None


# --- Options --------------------------------------------------------------------


@pytest.fixture
def renk():
    option = Option.objects.create(name="Renk", meaning="colour")
    kirmizi = OptionValue.objects.create(option=option, name="Kırmızı", code="KRM")
    return option, kirmizi


def test_a_source_maps_a_file_field_and_values_to_each_option(owner_api, renk):
    option, value = renk
    mapping = {**NESTED_MAPPING, f"option:{option.pk}": "colour"}
    matches = {str(option.pk): {"Red": value.pk}}
    response = create(owner_api, nested(mapping=mapping, option_matches=matches))
    assert response.status_code == HTTPStatus.CREATED, response.content
    saved = owner_api.get(f"{URL}/{response.json()['id']}").json()
    assert saved["mapping"][f"option:{option.pk}"] == "colour"
    assert saved["option_matches"] == matches


def test_a_mapping_for_an_option_that_does_not_exist_is_refused(owner_api):
    mapping = {**NESTED_MAPPING, "option:999": "colour"}
    refused(create(owner_api, nested(mapping=mapping)), "mapping")


def test_the_old_colour_and_size_fields_are_no_longer_mapping_keys(owner_api):
    for key in ("colour", "size"):
        refused(create(owner_api, nested(mapping={**NESTED_MAPPING, key: "x"})), key)


def test_a_value_of_another_option_cannot_be_matched(owner_api, renk):
    option, _ = renk
    other = Option.objects.create(name="Beden", meaning="size")
    wrong = OptionValue.objects.create(option=other, name="M", code="M")
    body = nested(option_matches={str(option.pk): {"Red": wrong.pk}})
    refused(create(owner_api, body), "option_matches")


def test_deleting_an_option_or_value_clears_it_from_every_source(owner_api, renk):
    from store_backend.services import option_admin  # noqa: PLC0415

    option, value = renk
    other = OptionValue.objects.create(option=option, name="Mavi", code="MAV")
    mapping = {**NESTED_MAPPING, f"option:{option.pk}": "colour"}
    matches = {str(option.pk): {"Red": value.pk, "Blue": other.pk}}
    saved = create(owner_api, nested(mapping=mapping, option_matches=matches)).json()
    owner = staff_member("Owner")

    option_admin.delete_value(owner, other.pk)
    assert ImportSource.objects.get(pk=saved["id"]).option_matches == {
        str(option.pk): {"Red": value.pk},
    }

    solo = Option.objects.create(name="Kumaş", meaning="material")
    body = nested(name="B", mapping={**mapping, f"option:{solo.pk}": "fabric"})
    other_saved = create(owner_api, body).json()
    option_admin.delete_option(owner, solo.pk)
    source = ImportSource.objects.get(pk=other_saved["id"])
    assert f"option:{solo.pk}" not in source.mapping
    # Saving it again is no longer refused for the Option that is gone.
    assert (
        owner_api.patch(f"{URL}/{source.pk}", {"name": "C"}).status_code
        == HTTPStatus.OK
    )
