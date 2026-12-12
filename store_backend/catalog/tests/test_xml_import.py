# ruff: noqa: EM101, E501, PLR2004
"""XML import: matching a file's values, the preview, and creating draft Products."""

from __future__ import annotations

import io
import re
from decimal import Decimal
from http import HTTPStatus

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from oscar.apps.catalogue.models import Product
from oscar.apps.catalogue.models import ProductClass
from PIL import Image

from store_backend.catalog.models import Brand
from store_backend.catalog.models import ImportRun
from store_backend.catalog.models import ImportSource
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionValue
from store_backend.catalog.tests import xml_samples
from store_backend.catalog.tests.test_import_sources import NESTED_MAPPING
from store_backend.services import audit
from store_backend.services import catalog
from store_backend.services import import_sources
from store_backend.services import media
from store_backend.services import options
from store_backend.services import product_classes
from store_backend.services import safe_fetch
from store_backend.services import xml_import_apply
from store_backend.staff.models import AuditEntry
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db

_CAPTURE = None

SOURCES = "/api/admin/import-sources"
PRODUCT = "/catalog/products/product"
VARIANT = "/catalog/products/product/variants/variant"


@pytest.fixture
def owner():
    return staff_member("Owner")


@pytest.fixture
def owner_api(api_for, owner):
    return api_for(owner, enrol=True)


@pytest.fixture
def store(owner):
    """What the sample file's values match to."""
    clothing = product_classes.create(
        owner,
        name="Kaynak giyim",
        size_scheme="letters",
        default_kdv_rate=10,
    )
    return {
        "class": clothing,
        "dress": catalog.create_category("Elbise"),
        "shirt": catalog.create_category("Gömlek"),
        "red": catalog.create_colour("Kırmızı", "#FF0000"),
        "blue": catalog.create_colour("Mavi", "#0000FF"),
    }


def make_source(store, *, colour_matches=None, size_matches=None, **changes):
    """A source whose file's `colour` and `size` elements fill the class's colour and
    size Options. The matches are given by Colour and size, as a file would say them;
    the default is Kırmızı and Mavi, and sizes by exact name."""
    for product_class in ProductClass.objects.all():
        options.sync_class(product_class)  # a new store has no class Options yet
    colours = (
        {"Kırmızı": store["red"], "Mavi": store["blue"]}
        if colour_matches is None
        else colour_matches
    )
    sizes = size_matches or {}
    mapping, matches = {}, {}
    for option in Option.objects.all():
        if option.meaning == "colour":
            mapping[import_sources.option_key(option.pk)] = "colour"
            matches[str(option.pk)] = {
                file_value: options.colour_value(colour).pk
                for file_value, colour in colours.items()
            }
        elif option.meaning == "size":
            mapping[import_sources.option_key(option.pk)] = "size"
            matches[str(option.pk)] = {
                file_value: option.values.get(name=size).pk
                for file_value, size in sizes.items()
                if option.values.filter(name=size).exists()
            }
    values = {
        "name": "Tedarikçi A",
        "shape": "nested",
        "item_path": PRODUCT,
        "variant_path": VARIANT,
        "mapping": {
            **NESTED_MAPPING,
            **mapping,
            "brand": "brand",
            "description": "description",
            "stock": "stock",
            "gender": "gender",
            "age_group": "agegroup",
        },
        "default_product_class": store["class"],
        "category_matches": {
            "Kadın > Elbise": {"category": store["dress"].pk, "product_class": None},
            "Erkek > Gömlek": {"category": store["shirt"].pk, "product_class": None},
        },
        "option_matches": matches,
    }
    if "mapping" in changes:  # the Options stay mapped, whatever else is
        changes["mapping"] = {**mapping, **changes["mapping"]}
    return ImportSource.objects.create(**{**values, **changes})


def upload(api, url, data=xml_samples.NESTED, **form):
    return api.client.post(
        url,
        {"file": SimpleUploadedFile("feed.xml", data, content_type="text/xml"), **form},
        headers=api.headers,
    )


def preview(api, source, data=xml_samples.NESTED):
    response = upload(api, f"{SOURCES}/{source.pk}/preview", data)
    assert response.status_code == HTTPStatus.OK, response.content
    body = response.json()
    return body, {i["code"]: i for i in body["items"]}


# --- the preview -------------------------------------------------------------------


def test_the_preview_lists_new_items_with_what_they_would_become(owner_api, store):
    body, items = preview(owner_api, make_source(store))
    assert body["counts"] == {
        "new": 2,
        "linked": 0,
        "update": 0,
        "unchanged": 0,
        "skipped": 0,
    }
    first = items["P1"]
    assert first["status"] == "new"
    assert first["title"] == "Yazlık Elbise"
    assert first["category"] == "Elbise"
    assert first["product_class"] == "Kaynak giyim"
    assert first["price"] == "199.90"
    assert first["brand"] == "Moda"
    assert first["brand_is_new"] is True
    assert [v["code"] for v in first["variants"]] == ["P1-K-M", "P1-K-L"]
    assert first["variants"][0]["options"] == ["Kırmızı", "M"]


def test_the_preview_lists_the_files_values_to_match_with_their_counts(
    owner_api,
    store,
):
    source = make_source(
        store,
        category_matches={
            "Kadın > Elbise": {"category": store["dress"].pk, "product_class": None},
        },
        colour_matches={},
    )
    body, _ = preview(owner_api, source)
    assert body["values"]["categories"] == [
        {"value": "Erkek > Gömlek", "count": 1, "matched": False},
        {"value": "Kadın > Elbise", "count": 1, "matched": True},
    ]
    by_option = {o["name"]: o["values"] for o in body["values"]["options"]}
    # No saved match, but each is exactly the name of a value of its Option.
    assert by_option["Renk"] == [
        {"value": "Kırmızı", "count": 2, "matched": True},
        {"value": "Mavi", "count": 1, "matched": True},
    ]
    assert by_option["Beden"] == [
        {"value": "M", "count": 2, "matched": True},
        {"value": "L", "count": 1, "matched": True},
    ]


def test_a_file_value_with_no_match_and_no_exact_name_is_listed_unmatched(
    owner_api,
    store,
):
    raw = xml_samples.NESTED.replace(
        b"<colour>Mavi</colour>",
        b"<colour>Lacivert</colour>",
    )
    body, _ = preview(owner_api, make_source(store), raw)
    renk = next(o for o in body["values"]["options"] if o["name"] == "Renk")
    assert {"value": "Lacivert", "count": 1, "matched": False} in renk["values"]


def test_the_preview_writes_nothing(owner_api, store):
    products, brands = Product.objects.count(), Brand.objects.count()
    preview(owner_api, make_source(store))
    assert (Product.objects.count(), Brand.objects.count()) == (products, brands)


def test_an_item_with_an_unmatched_category_is_skipped_with_the_reason(
    owner_api,
    store,
):
    source = make_source(store, category_matches={})
    body, items = preview(owner_api, source)
    assert body["counts"]["skipped"] == 2
    assert items["P1"]["status"] == "skipped"
    assert "Kadın > Elbise" in items["P1"]["reasons"][0]


def test_an_unmatched_colour_skips_only_its_item(owner_api, store):
    raw = xml_samples.NESTED.replace(
        "<colour>Kırmızı</colour>".encode(),
        b"<colour>Red</colour>",
    )
    _, items = preview(owner_api, make_source(store), raw)
    assert items["P1"]["status"] == "skipped"
    assert "Red" in " ".join(items["P1"]["reasons"])
    assert "Renk" in " ".join(items["P1"]["reasons"])
    assert items["P2"]["status"] == "new"


def test_a_saved_match_maps_a_file_value_to_a_value_of_the_option(owner_api, store):
    raw = xml_samples.NESTED.replace(
        "<colour>Kırmızı</colour>".encode(),
        b"<colour>Red</colour>",
    )
    source = make_source(
        store,
        colour_matches={"Red": store["red"], "Mavi": store["blue"]},
    )
    _, items = preview(owner_api, source, raw)
    assert items["P1"]["status"] == "new"
    assert items["P1"]["variants"][0]["options"][0] == "Kırmızı"


def test_a_value_matched_to_a_deactivated_value_skips_the_item(owner_api, store):
    source = make_source(store)
    OptionValue.objects.filter(name="Kırmızı").update(is_active=False)
    _, items = preview(owner_api, source)
    assert items["P1"]["status"] == "skipped"
    assert items["P2"]["status"] == "new"


def test_an_option_the_source_maps_no_field_to_skips_the_item(owner_api, store):
    source = make_source(store)
    renk = Option.objects.get(meaning="colour")
    source.mapping.pop(import_sources.option_key(renk.pk))
    source.save()
    _, items = preview(owner_api, source)
    assert {i["status"] for i in items.values()} == {"skipped"}
    assert "Renk" in items["P1"]["reasons"][0]


def test_two_variants_with_the_same_values_skip_the_item(owner_api, store):
    raw = xml_samples.NESTED.replace(b"<size>L</size>", b"<size>M</size>", 1)
    _, items = preview(owner_api, make_source(store), raw)
    assert items["P1"]["status"] == "skipped"
    assert "iki varyantta" in items["P1"]["reasons"][0]


def test_a_size_must_be_matched_or_be_the_name_of_one_of_the_options_values(
    owner_api,
    store,
):
    raw = xml_samples.NESTED.replace(b"<size>M</size>", b"<size>Medium</size>", 1)
    _, items = preview(owner_api, make_source(store), raw)
    assert items["P1"]["status"] == "skipped"
    assert "Medium" in " ".join(items["P1"]["reasons"])
    source = make_source(store, name="B", size_matches={"Medium": "M"})
    _, items = preview(owner_api, source, raw)
    assert items["P1"]["status"] == "new"
    assert items["P1"]["variants"][0]["options"] == ["Kırmızı", "M"]


def test_a_category_match_can_pick_its_own_product_class(owner_api, store, owner):
    shoes = product_classes.create(
        owner,
        name="Kaynak ayakkabı",
        size_scheme="shoes",
        default_kdv_rate=10,
    )
    matches = {
        "Kadın > Elbise": {"category": store["dress"].pk, "product_class": shoes.pk},
        "Erkek > Gömlek": {"category": store["shirt"].pk, "product_class": None},
    }
    _, items = preview(owner_api, make_source(store, category_matches=matches))
    # The shoe scheme has no letter sizes, so P1 is skipped for its size, not its class.
    assert items["P1"]["product_class"] == "Kaynak ayakkabı"
    assert items["P1"]["status"] == "skipped"
    assert items["P2"]["product_class"] == "Kaynak giyim"


def test_without_any_class_the_item_is_skipped(owner_api, store):
    _, items = preview(owner_api, make_source(store, default_product_class=None))
    assert items["P1"]["status"] == "skipped"
    assert "sınıf" in items["P1"]["reasons"][0].lower()


def test_an_existing_brand_is_not_new(owner_api, store):
    catalog.create_brand("moda")
    _, items = preview(owner_api, make_source(store))
    assert items["P1"]["brand_is_new"] is False


def test_a_variant_whose_barcode_exists_is_linked_and_its_item_is_not_new(
    owner_api,
    store,
):
    parent = catalog.create_product(
        title="Eski elbise",
        product_class=store["class"],
        category=store["dress"],
        shelf_price="120",
    )
    catalog.create_variant(
        parent,
        colour=store["red"],
        size="M",
        barcode="4006381333931",
    )
    _, items = preview(owner_api, make_source(store))
    assert items["P1"]["status"] == "linked"
    assert items["P1"]["variants"][0]["barcode_exists"] is True
    assert items["P2"]["status"] == "new"


def test_titles_are_never_used_to_match(owner_api, store):
    catalog.create_product(
        title="Yazlık Elbise",
        product_class=store["class"],
        category=store["dress"],
        shelf_price="120",
    )
    _, items = preview(owner_api, make_source(store))
    assert items["P1"]["status"] == "new"


@pytest.mark.parametrize(
    ("markup", "step", "price"),
    [
        (None, 1, "199.90"),
        ("1.5", 1, "300.00"),
        ("1.5", 10, "300.00"),
        ("1.35", 5, "270.00"),
    ],
)
def test_the_price_follows_the_source_rule(owner_api, store, markup, step, price):
    source = make_source(
        store,
        price_markup=Decimal(markup) if markup else None,
        price_round=step,
    )
    _, items = preview(owner_api, source)
    assert items["P1"]["price"] == price


def test_a_price_that_is_not_a_number_skips_the_item(owner_api, store):
    raw = xml_samples.NESTED.replace(b">199.90<", ">pahalı<".encode())
    _, items = preview(owner_api, make_source(store), raw)
    assert items["P1"]["status"] == "skipped"
    assert "fiyat" in items["P1"]["reasons"][0].lower()


def test_the_description_is_converted_and_a_long_one_is_flagged(owner_api, store):
    _, items = preview(owner_api, make_source(store))
    assert items["P1"]["description"] == "Hafif **kumaş**"
    assert items["P1"]["description_cut"] is False
    long = b"<![CDATA[<p>" + b"z" * 6000 + b"</p>]]>"
    raw = xml_samples.NESTED.replace(
        "<![CDATA[<p>Hafif <b>kumaş</b></p>]]>".encode(),
        long,
    )
    _, items = preview(owner_api, make_source(store, name="B"), raw)
    assert items["P1"]["description_cut"] is True
    assert len(items["P1"]["description"]) == catalog.DESCRIPTION_MAX


def test_their_stock_is_shown_for_information(owner_api, store):
    _, items = preview(owner_api, make_source(store))
    assert [v["file_stock"] for v in items["P1"]["variants"]] == [5, 0]
    assert items["P1"]["variants"][0]["stock_applies"] is False
    source = make_source(store, name="B", stock_mode="mine")
    _, items = preview(owner_api, source)
    assert items["P1"]["variants"][0]["stock_applies"] is True


def test_an_unreadable_file_is_refused_and_changes_nothing(owner_api, store):
    source = make_source(store)
    response = upload(owner_api, f"{SOURCES}/{source.pk}/preview", b"<a><b>")
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


# --- creating the ticked items as drafts ----------------------------------------------

RUNS = "/api/admin/import-sources/{}/runs"


@pytest.fixture(autouse=True)
def _commit_hooks(django_capture_on_commit_callbacks):
    """A run is queued on commit: run those hooks around each request."""
    global _CAPTURE  # noqa: PLW0603
    _CAPTURE = django_capture_on_commit_callbacks


def start(api, source, codes, data=xml_samples.NESTED):
    with _CAPTURE(execute=True):
        response = upload(api, RUNS.format(source.pk), data, codes=codes)
    assert response.status_code == HTTPStatus.ACCEPTED, response.content
    return response.json()


def run_of(api, source, run_id):
    return api.get(f"{RUNS.format(source.pk)}/{run_id}").json()


def outcomes(run):
    return {r["code"]: r["outcome"] for r in run["results"]}


def draft(title):
    return Product.objects.get(title=title, structure=Product.PARENT)


def test_only_the_ticked_items_are_created_and_as_drafts(owner_api, store):
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert run["status"] == "done"
    assert outcomes(run) == {"P1": "created"}
    product = draft("Yazlık Elbise")
    assert product.is_public is False
    assert product.profile.status == "draft"
    assert not Product.objects.filter(title="Keten Gömlek").exists()


def test_a_created_product_has_what_the_file_and_the_matches_say(owner_api, store):
    source = make_source(store, price_markup=Decimal("1.5"))
    start(owner_api, source, ["P1"])
    product = draft("Yazlık Elbise")
    assert product.product_class == store["class"]
    assert product.categories.get() == store["dress"]
    assert product.profile.shelf_price == Decimal("300.00")
    assert product.profile.brand.name == "Moda"
    assert product.description == "Hafif **kumaş**"
    assert (product.profile.gender, product.profile.age_group) == ("female", "adult")
    variants = {v.variant_profile.barcode: v for v in product.children.all()}
    first = variants["4006381333931"]
    assert (first.variant_profile.colour, first.variant_profile.size) == (
        store["red"],
        "M",
    )


def test_an_unknown_brand_is_created_but_a_known_one_is_reused(owner_api, store):
    existing = catalog.create_brand("MODA")
    source = make_source(store)
    start(owner_api, source, ["P1"])
    assert Brand.objects.filter(name__iexact="moda").get() == existing


def test_the_source_remembers_its_own_codes(owner_api, store):
    source = make_source(store)
    start(owner_api, source, ["P1"])
    item = source.imported_items.get(code="P1")
    assert item.product == draft("Yazlık Elbise")
    assert sorted(source.imported_variants.values_list("code", flat=True)) == [
        "P1-K-L",
        "P1-K-M",
    ]
    again = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert outcomes(again) == {"P1": "skipped"}
    parents = Product.objects.filter(title="Yazlık Elbise", structure=Product.PARENT)
    assert parents.count() == 1


def test_a_variant_whose_barcode_exists_is_linked_not_duplicated(owner_api, store):
    parent = catalog.create_product(
        title="Eski elbise",
        product_class=store["class"],
        category=store["dress"],
        shelf_price="120",
    )
    old = catalog.create_variant(
        parent,
        colour=store["red"],
        size="M",
        barcode="4006381333931",
    )
    source = make_source(store)
    before = Product.objects.count()
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert outcomes(run) == {"P1": "linked"}
    assert Product.objects.count() == before
    assert source.imported_variants.get(code="P1-K-M").variant == old
    assert source.imported_items.get(code="P1").product == parent


def test_their_stock_never_changes_the_shops_stock(owner_api, store):
    source = make_source(store)
    start(owner_api, source, ["P1"])
    stocks = {
        v.variant_profile.sku: v.stockrecords.get().num_in_stock
        for v in draft("Yazlık Elbise").children.all()
    }
    assert set(stocks.values()) == {0}


def test_my_stock_sets_stock_through_the_audited_path(owner_api, store):
    source = make_source(store, stock_mode="mine")
    start(owner_api, source, ["P1"])
    variant = draft("Yazlık Elbise").children.get(
        variant_profile__barcode="4006381333931",
    )
    assert variant.stockrecords.get().num_in_stock == 5
    entries = AuditEntry.objects.filter(action=audit.Action.STOCK_ADJUSTMENT.value)
    assert entries.count() == 1  # the file's other variant has 0: nothing to record


def test_a_skipped_or_unknown_item_that_is_ticked_is_listed_not_created(
    owner_api,
    store,
):
    source = make_source(store, category_matches={})
    run = run_of(owner_api, source, start(owner_api, source, ["P1", "Z9"])["id"])
    assert outcomes(run) == {"P1": "skipped", "Z9": "skipped"}
    assert "Kategori" in run["results"][0]["reason"]
    assert not Product.objects.filter(title="Yazlık Elbise").exists()


def test_good_items_apply_and_a_bad_one_is_listed_with_its_reason(
    owner_api,
    store,
    monkeypatch,
):
    real = catalog.create_variant_from_values

    def fail_on_the_large_size(product, *, value_ids, **rest):
        large = OptionValue.objects.filter(pk__in=value_ids, name="L").exists()
        if product.title == "Yazlık Elbise" and large:
            msg = "Bu barkod zaten kullanılıyor."
            raise catalog.ConflictError(msg, code="barcode_taken")
        return real(product, value_ids=value_ids, **rest)

    monkeypatch.setattr(catalog, "create_variant_from_values", fail_on_the_large_size)
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1", "P2"])["id"])
    assert outcomes(run) == {"P1": "failed", "P2": "created"}
    assert "barkod" in run["results"][0]["reason"]
    # The failed item left nothing behind: no half-made Product, nothing remembered.
    assert not Product.objects.filter(title="Yazlık Elbise").exists()
    assert not source.imported_items.filter(code="P1").exists()
    assert draft("Keten Gömlek")


def test_a_big_import_runs_in_chunks_and_reports_when_done(
    owner_api,
    store,
    monkeypatch,
):
    monkeypatch.setattr(xml_import_apply, "CHUNK", 1)
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1", "P2"])["id"])
    assert (run["status"], run["done"], run["total"]) == ("done", 2, 2)
    assert outcomes(run) == {"P1": "created", "P2": "created"}
    assert ImportRun.objects.get(pk=run["id"]).payload == []


def test_a_finished_import_is_audited(owner_api, store):
    source = make_source(store)
    start(owner_api, source, ["P1", "P2"])
    entry = AuditEntry.objects.get(action=audit.Action.CATALOGUE_IMPORT.value)
    assert "Tedarikçi A" in entry.summary


def test_an_unreadable_file_creates_no_run(owner_api, store):
    source = make_source(store)
    response = upload(owner_api, RUNS.format(source.pk), b"<a><b>", codes=["P1"])
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert ImportRun.objects.count() == 0


# --- downloading the photos ----------------------------------------------------------

SHARED_1 = "https://sup.example/1.jpg"
SHARED_2 = "https://sup.example/2.jpg"
RED_M = "https://sup.example/red-m.jpg"


def jpeg_bytes(size=(900, 900), colour="red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG")
    return out.getvalue()


class FakeWeb:
    """Stands in for `safe_fetch.fetch`: serves a JPEG, or fails for chosen URLs."""

    def __init__(self, fail=None, data=None):
        self.fail = fail or {}
        self.data = data or jpeg_bytes()
        self.calls = []

    def __call__(self, url, **options):
        self.calls.append((url, options))
        if url in self.fail:
            raise safe_fetch.FetchError(self.fail[url])
        return safe_fetch.Fetched(self.data, "image/jpeg", url)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Nothing here may reach the network; tests that want photos use `web`."""

    def refuse(url, **options):
        raise safe_fetch.FetchError("network")

    monkeypatch.setattr(safe_fetch, "fetch", refuse)


@pytest.fixture
def web(monkeypatch):
    fake = FakeWeb()
    monkeypatch.setattr(safe_fetch, "fetch", fake)
    return fake


def with_variant_image(raw: bytes, url: str = RED_M) -> bytes:
    """The sample file with an image inside its first variant."""
    marker = "<colour>Kırmızı</colour><size>M</size>".encode()
    return raw.replace(
        marker,
        marker + f"<images><image>{url}</image></images>".encode(),
        1,
    )


def photo_source(store, **changes):
    mapping = {**NESTED_MAPPING, "variant_photos": "images/image"}
    return make_source(store, mapping=mapping, **changes)


def photos_of(title):
    return list(draft(title).photos.order_by("sort_order"))


def test_the_preview_counts_each_items_photos(owner_api, store):
    raw = with_variant_image(xml_samples.NESTED)
    _, items = preview(owner_api, photo_source(store), raw)
    assert items["P1"]["photo_count"] == 3
    assert items["P2"]["photo_count"] == 0


def test_photos_are_downloaded_and_stored_by_the_store(owner_api, store, web):
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert run["status"] == "done"
    photos = photos_of("Yazlık Elbise")
    assert len(photos) == 2
    assert [p.is_primary for p in photos] == [True, False]
    assert all(p.colour is None for p in photos)  # shared by every colour
    assert all(p.original.startswith("products/") for p in photos)  # never a link
    assert [c[0] for c in web.calls] == [SHARED_1, SHARED_2]


def test_a_variants_photo_is_tagged_with_its_colour_and_comes_after_the_shared_ones(
    owner_api,
    store,
    web,
):
    source = photo_source(store)
    raw = with_variant_image(xml_samples.NESTED)
    start(owner_api, source, ["P1"], raw)
    photos = photos_of("Yazlık Elbise")
    assert [(p.colour_id if p.colour else None) for p in photos] == [
        None,
        None,
        store["red"].pk,
    ]


def test_a_url_in_both_lists_is_downloaded_once_and_stays_shared(owner_api, store, web):
    source = photo_source(store)
    raw = with_variant_image(xml_samples.NESTED, SHARED_1)
    start(owner_api, source, ["P1"], raw)
    assert [c[0] for c in web.calls] == [SHARED_1, SHARED_2]
    assert all(p.colour is None for p in photos_of("Yazlık Elbise"))


def test_photos_are_fetched_with_the_media_limits(owner_api, store, web):
    start(owner_api, make_source(store), ["P1"])
    options = web.calls[0][1]
    assert options["max_bytes"] == media.MAX_BYTES
    assert set(options["allowed_types"]) >= {"image/jpeg", "image/png", "image/webp"}


def test_a_failed_photo_is_reported_and_the_item_is_still_created(
    owner_api,
    store,
    web,
):
    web.fail = {SHARED_1: "status"}
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    result = run["results"][0]
    assert result["outcome"] == "created"
    assert len(result["photo_problems"]) == 1
    assert SHARED_1 in result["photo_problems"][0]
    assert result["photos"] == 1
    assert len(photos_of("Yazlık Elbise")) == 1


def test_a_download_that_is_not_an_image_is_reported(owner_api, store, web):
    web.data = b"<html>not a photo</html>"
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert run["results"][0]["outcome"] == "created"
    assert len(run["results"][0]["photo_problems"]) == 2
    assert photos_of("Yazlık Elbise") == []


def test_a_photo_that_is_too_small_is_reported(owner_api, store, web):
    web.data = jpeg_bytes((100, 100))
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert "800" in run["results"][0]["photo_problems"][0]


def test_photos_beyond_the_limit_are_reported(owner_api, store, web):
    urls = "".join(f"<image>https://sup.example/{i}.jpg</image>" for i in range(14))
    raw = re.sub(
        rb"<images>.*?</images>",
        f"<images>{urls}</images>".encode(),
        xml_samples.NESTED,
        count=1,
        flags=re.S,
    )
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"], raw)["id"])
    assert len(photos_of("Yazlık Elbise")) == media.MAX_IMAGES
    assert len(run["results"][0]["photo_problems"]) == 2


def test_a_linked_item_downloads_nothing(owner_api, store, web):
    parent = catalog.create_product(
        title="Eski elbise",
        product_class=store["class"],
        category=store["dress"],
        shelf_price="120",
    )
    catalog.create_variant(
        parent,
        colour=store["red"],
        size="M",
        barcode="4006381333931",
    )
    source = make_source(store)
    start(owner_api, source, ["P1"])
    assert web.calls == []


def test_photos_are_done_in_chunks_and_the_run_waits_for_them(
    owner_api,
    store,
    web,
    monkeypatch,
):
    monkeypatch.setattr(xml_import_apply, "PHOTO_CHUNK", 1)
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert run["status"] == "done"
    assert (run["photos_done"], run["photos_total"]) == (2, 2)
    assert len(photos_of("Yazlık Elbise")) == 2
    assert ImportRun.objects.get(pk=run["id"]).photo_jobs == []


def test_an_item_that_failed_to_be_created_has_no_photos_fetched(
    owner_api,
    store,
    web,
    monkeypatch,
):
    def refuse(*args, **kwargs):
        msg = "boom"
        raise catalog.ConflictError(msg, code="x")

    monkeypatch.setattr(catalog, "create_variant_from_values", refuse)
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert run["results"][0]["outcome"] == "failed"
    assert web.calls == []


# --- the cost price and the first import ------------------------------------------------


def test_the_cost_price_is_the_file_price_and_the_selling_price_follows_the_rule(
    owner_api,
    store,
):
    source = make_source(store, price_markup=Decimal("1.5"))
    start(owner_api, source, ["P1"])
    profile = draft("Yazlık Elbise").profile
    assert profile.cost_price == Decimal("199.90")
    assert profile.shelf_price == Decimal("300.00")


# --- re-importing a newer file ----------------------------------------------------------


def first_import(api, source, codes=("P1", "P2")):
    run = run_of(api, source, start(api, source, list(codes))["id"])
    assert run["status"] == "done"
    return run


def edit(raw: bytes | str, old: str, new: str) -> bytes:
    data = raw.encode() if isinstance(raw, str) else raw
    assert old.encode() in data, old
    return data.replace(old.encode(), new.encode(), 1)


def reimport(api, source, raw):
    return preview(api, source, raw)


def change_of(item, field, variant=None):
    found = [
        c for c in item["changes"] if c["field"] == field and c["variant"] == variant
    ]
    assert len(found) <= 1
    return found[0] if found else None


def test_the_same_file_again_changes_nothing(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    body, items = reimport(owner_api, source, xml_samples.NESTED)
    assert (items["P1"]["status"], items["P2"]["status"]) == ("unchanged", "unchanged")
    assert items["P1"]["changes"] == []
    assert body["missing"] == []
    assert body["brake"] == {"tripped": False, "reasons": []}
    assert body["counts"]["unchanged"] == 2


def test_a_new_cost_price_in_the_file_is_an_update_by_default(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "199.90", "210.00")
    _, items = reimport(owner_api, source, raw)
    assert items["P1"]["status"] == "update"
    assert change_of(items["P1"], "cost_price") == {
        "field": "cost_price",
        "label": "Maliyet fiyatı",
        "variant": None,
        "old": "199.90",
        "new": "210.00",
    }
    assert change_of(items["P1"], "price") is None  # selling price is off by default
    assert items["P2"]["status"] == "unchanged"


def test_the_selling_price_changes_only_when_enabled_and_follows_the_rule(
    owner_api,
    store,
):
    source = make_source(store, price_markup=Decimal("1.5"))
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "199.90", "210.00")
    _, items = reimport(owner_api, source, raw)
    assert change_of(items["P1"], "price") is None
    source.overwrite = ["cost_price", "price"]
    source.save()
    _, items = reimport(owner_api, source, raw)
    assert change_of(items["P1"], "price") == {
        "field": "price",
        "label": "Satış fiyatı",
        "variant": None,
        "old": "300.00",
        "new": "315.00",
    }


@pytest.mark.parametrize(
    ("field", "old", "new", "expected"),
    [
        (
            "title",
            "<title>Yazlık Elbise</title>",
            "<title>Yaz Elbisesi</title>",
            "Yaz Elbisesi",
        ),
        ("brand", "<brand>Moda</brand>", "<brand>Şık</brand>", "Şık"),
        ("gender", "<gender>female</gender>", "<gender>unisex</gender>", "unisex"),
        (
            "age_group",
            "<agegroup>adult</agegroup>",
            "<agegroup>kids</agegroup>",
            "kids",
        ),
    ],
)
def test_other_fields_change_only_when_the_source_may_overwrite_them(  # noqa: PLR0913, PLR0917
    owner_api,
    store,
    field,
    old,
    new,
    expected,
):
    source = make_source(store)
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, old, new)
    _, items = reimport(owner_api, source, raw)
    assert items["P1"]["status"] == "unchanged"  # not in the default overwrite list
    source.overwrite = [field]
    source.save()
    _, items = reimport(owner_api, source, raw)
    assert items["P1"]["status"] == "update"
    assert change_of(items["P1"], field)["new"] == expected


def test_a_value_the_file_leaves_out_never_clears_what_the_shop_has(owner_api, store):
    source = make_source(
        store,
        overwrite=[
            "title",
            "brand",
            "description",
            "gender",
            "age_group",
            "cost_price",
        ],
    )
    first_import(owner_api, source)
    raw = xml_samples.NESTED
    for tag in ("title", "brand", "description", "gender", "agegroup"):
        raw = re.sub(
            rf"<{tag}>.*?</{tag}>".encode(),
            b"",
            raw,
            count=1,
            flags=re.S,
        )
    _, items = reimport(owner_api, source, raw)
    assert items["P1"]["status"] == "unchanged"
    assert items["P1"]["changes"] == []


def test_a_brand_that_differs_only_in_case_is_not_a_change(owner_api, store):
    source = make_source(store, overwrite=["brand"])
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "<brand>Moda</brand>", "<brand>MODA</brand>")
    _, items = reimport(owner_api, source, raw)
    assert items["P1"]["status"] == "unchanged"


def test_a_changed_description_is_compared_after_conversion(owner_api, store):
    source = make_source(store, overwrite=["description"])
    first_import(owner_api, source)
    _, items = reimport(owner_api, source, xml_samples.NESTED)
    assert items["P1"]["status"] == "unchanged"  # the same HTML is the same Markdown
    raw = edit(xml_samples.NESTED, "Hafif <b>kumaş</b>", "Ağır <i>kumaş</i>")
    _, items = reimport(owner_api, source, raw)
    assert change_of(items["P1"], "description")["new"] == "Ağır *kumaş*"


def test_my_stock_follows_the_file_for_each_known_variant(owner_api, store):
    source = make_source(store, stock_mode="mine")
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "<stock>5</stock>", "<stock>8</stock>")
    _, items = reimport(owner_api, source, raw)
    assert change_of(items["P1"], "stock", "P1-K-M") == {
        "field": "stock",
        "label": "Stok",
        "variant": "P1-K-M",
        "old": "5",
        "new": "8",
    }
    assert change_of(items["P1"], "stock", "P1-K-L") is None


def test_my_stock_compares_with_what_is_on_the_shelf_now(owner_api, store):
    source = make_source(store, stock_mode="mine")
    first_import(owner_api, source)
    variant = draft("Yazlık Elbise").children.get(
        variant_profile__barcode="4006381333931",
    )
    record = variant.stockrecords.get()
    record.num_in_stock = 3  # sold in the shop since
    record.save()
    _, items = reimport(owner_api, source, xml_samples.NESTED)
    assert change_of(items["P1"], "stock", "P1-K-M")["old"] == "3"
    assert change_of(items["P1"], "stock", "P1-K-M")["new"] == "5"


def test_their_stock_never_shows_as_a_change(owner_api, store):
    source = make_source(store, stock_mode="theirs", overwrite=["stock", "cost_price"])
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "<stock>5</stock>", "<stock>8</stock>")
    _, items = reimport(owner_api, source, raw)
    assert items["P1"]["status"] == "unchanged"
    assert change_of(items["P1"], "stock", "P1-K-M") is None


def test_stock_is_left_alone_when_the_source_may_not_overwrite_it(owner_api, store):
    source = make_source(store, stock_mode="mine", overwrite=["cost_price"])
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "<stock>5</stock>", "<stock>8</stock>")
    _, items = reimport(owner_api, source, raw)
    assert items["P1"]["status"] == "unchanged"


def test_known_items_that_are_not_in_the_file_are_listed_as_missing(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    raw = re.sub(
        rb'<product id="P2">.*?</product>',
        b"",
        xml_samples.NESTED,
        flags=re.S,
    )
    body, items = reimport(owner_api, source, raw)
    assert body["missing"] == [{"code": "P2", "title": "Keten Gömlek"}]
    assert "P2" not in items
    assert items["P1"]["status"] == "unchanged"


def test_a_variant_that_is_new_or_gone_is_listed_not_acted_on(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, 'sku="P1-K-L"', 'sku="P1-K-XL"')
    _, items = reimport(owner_api, source, raw)
    assert items["P1"]["new_variants"] == ["P1-K-XL"]
    assert items["P1"]["missing_variants"] == ["P1-K-L"]
    assert items["P1"]["status"] == "unchanged"


def test_a_new_item_in_a_newer_file_stays_new_beside_the_known_ones(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source, ["P1"])
    body, items = reimport(owner_api, source, xml_samples.NESTED)
    assert (items["P1"]["status"], items["P2"]["status"]) == ("unchanged", "new")
    assert body["missing"] == []


def test_a_known_item_whose_price_cannot_be_read_is_skipped_with_the_reason(
    owner_api,
    store,
):
    source = make_source(store)
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, ">199.90<", ">pahalı<")
    _, items = reimport(owner_api, source, raw)
    assert items["P1"]["status"] == "skipped"
    assert "fiyat" in items["P1"]["reasons"][0].lower()


def test_a_known_item_does_not_need_its_matches_any_more(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    source.category_matches = {}
    source.option_matches = {}
    source.save()
    _, items = reimport(owner_api, source, xml_samples.NESTED)
    assert items["P1"]["status"] == "unchanged"


# --- the brake in the preview ----------------------------------------------------------


def test_an_empty_file_trips_the_brake(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    raw = b"<catalog><products></products></catalog>"
    body, _ = reimport(owner_api, source, raw)
    assert body["brake"]["tripped"] is True
    assert "boş" in body["brake"]["reasons"][0]
    assert [m["code"] for m in body["missing"]] == ["P1", "P2"]


def test_too_many_missing_items_trip_the_brake(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    raw = re.sub(
        rb'<product id="P2">.*?</product>',
        b"",
        xml_samples.NESTED,
        flags=re.S,
    )
    body, _ = reimport(owner_api, source, raw)
    assert body["brake"]["tripped"] is True  # 1 of 2 known items is 50%
    assert any("%30" in r for r in body["brake"]["reasons"])


def test_a_halved_cost_price_trips_the_brake(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "199.90", "90.00")
    body, _ = reimport(owner_api, source, raw)
    assert body["brake"]["tripped"] is True
    assert any("P1" in r and "maliyet" in r for r in body["brake"]["reasons"])


def test_a_price_that_is_not_written_cannot_trip_the_brake(owner_api, store):
    source = make_source(store, overwrite=["stock"])
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "199.90", "10.00")
    body, items = reimport(owner_api, source, raw)
    assert body["brake"]["tripped"] is False
    assert items["P1"]["status"] == "unchanged"


def test_a_selling_price_halved_by_the_file_trips_the_brake_when_it_is_written(
    owner_api,
    store,
):
    source = make_source(store, overwrite=["price"])
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "199.90", "90.00")
    body, _ = reimport(owner_api, source, raw)
    assert body["brake"]["tripped"] is True
    assert any("satış" in r for r in body["brake"]["reasons"])


def test_a_first_import_of_an_empty_file_is_not_a_re_import(owner_api, store):
    body, _ = reimport(owner_api, make_source(store), b"<catalog><products/></catalog>")
    assert body["brake"]["tripped"] is False


# --- applying a re-import ----------------------------------------------------------------


def update_run(api, source, raw, codes):
    run = start(api, source, codes, raw)
    return run_of(api, source, run["id"])


def on_hand(variant_barcode):
    variant = Product.objects.get(variant_profile__barcode=variant_barcode)
    return variant.stockrecords.get().num_in_stock


def entries(action):
    return AuditEntry.objects.filter(action=action.value)


def test_a_known_items_cost_price_is_updated_and_the_change_is_audited(
    owner_api,
    store,
):
    source = make_source(store, price_markup=Decimal("1.5"))
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "199.90", "210.00")
    run = update_run(owner_api, source, raw, ["P1"])
    assert run["status"] == "done"
    assert outcomes(run) == {"P1": "updated"}
    assert run["results"][0]["updated"] == ["Maliyet fiyatı"]
    profile = draft("Yazlık Elbise").profile
    assert profile.cost_price == Decimal("210.00")
    assert profile.shelf_price == Decimal("300.00")  # selling price is not overwritten
    assert entries(audit.Action.PRICE_CHANGE).count() == 1


def test_the_selling_price_follows_the_source_rule_when_enabled(owner_api, store):
    source = make_source(
        store,
        price_markup=Decimal("1.5"),
        overwrite=["cost_price", "price"],
    )
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "199.90", "210.00")
    update_run(owner_api, source, raw, ["P1"])
    profile = draft("Yazlık Elbise").profile
    assert (profile.cost_price, profile.shelf_price) == (
        Decimal("210.00"),
        Decimal("315.00"),
    )


def test_a_published_product_is_updated_and_stays_published(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    product = draft("Yazlık Elbise")
    product.profile.status = "published"
    product.profile.save()
    Product.objects.filter(pk=product.pk).update(is_public=True)
    raw = edit(xml_samples.NESTED, "199.90", "210.00")
    update_run(owner_api, source, raw, ["P1"])
    product.refresh_from_db()
    assert product.profile.cost_price == Decimal("210.00")
    assert product.profile.status == "published"
    assert product.is_public is True


def test_the_other_overwritable_fields_are_written(owner_api, store):
    source = make_source(
        store,
        overwrite=["title", "description", "brand", "gender", "age_group"],
    )
    first_import(owner_api, source)
    raw = xml_samples.NESTED.decode()
    for old, new in [
        ("<title>Yazlık Elbise</title>", "<title>Yaz Elbisesi</title>"),
        ("Hafif <b>kumaş</b>", "Ağır <i>kumaş</i>"),
        ("<brand>Moda</brand>", "<brand>Şık</brand>"),
        ("<gender>female</gender>", "<gender>unisex</gender>"),
        ("<agegroup>adult</agegroup>", "<agegroup>kids</agegroup>"),
    ]:
        raw = raw.replace(old, new)
    run = update_run(owner_api, source, raw.encode(), ["P1"])
    assert outcomes(run) == {"P1": "updated"}
    product = Product.objects.get(title="Yaz Elbisesi", structure=Product.PARENT)
    assert product.description == "Ağır *kumaş*"
    assert product.profile.brand.name == "Şık"
    assert (product.profile.gender, product.profile.age_group) == ("unisex", "kids")


def test_my_stock_is_set_to_the_files_number_through_the_audited_path(owner_api, store):
    source = make_source(store, stock_mode="mine")
    first_import(owner_api, source)
    before = entries(audit.Action.STOCK_ADJUSTMENT).count()
    raw = edit(xml_samples.NESTED, "<stock>5</stock>", "<stock>8</stock>")
    run = update_run(owner_api, source, raw, ["P1"])
    assert on_hand("4006381333931") == 8
    assert run["results"][0]["updated"] == ["Stok (P1-K-M)"]
    assert entries(audit.Action.STOCK_ADJUSTMENT).count() == before + 1


def test_my_stock_replaces_what_the_shop_has_even_after_sales(owner_api, store):
    source = make_source(store, stock_mode="mine")
    first_import(owner_api, source)
    variant = Product.objects.get(variant_profile__barcode="4006381333931")
    record = variant.stockrecords.get()
    record.num_in_stock = 3  # sold in the shop since
    record.save()
    update_run(owner_api, source, xml_samples.NESTED, ["P1"])
    assert on_hand("4006381333931") == 5


def test_their_stock_is_never_written_by_a_re_import(owner_api, store):
    source = make_source(store, stock_mode="theirs", overwrite=["stock", "cost_price"])
    first_import(owner_api, source)
    raw = edit(xml_samples.NESTED, "<stock>5</stock>", "<stock>8</stock>")
    raw = edit(raw, "199.90", "210.00")
    update_run(owner_api, source, raw, ["P1"])
    assert on_hand("4006381333931") == 0
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("210.00")


def test_only_the_ticked_updates_are_applied_and_new_items_wait_to_be_ticked(
    owner_api,
    store,
):
    source = make_source(store)
    first_import(owner_api, source, ["P1"])
    raw = edit(xml_samples.NESTED, "199.90", "210.00")
    run = update_run(owner_api, source, raw, [])  # nothing ticked
    assert run["total"] == 0
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("199.90")
    assert not Product.objects.filter(title="Keten Gömlek").exists()
    run = update_run(owner_api, source, raw, ["P2"])  # only the new one
    assert outcomes(run) == {"P2": "created"}
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("199.90")


def test_an_unchanged_item_that_is_ticked_is_listed_as_not_taken(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    run = update_run(owner_api, source, xml_samples.NESTED, ["P1"])
    assert outcomes(run) == {"P1": "skipped"}
    assert "Değişiklik yok" in run["results"][0]["reason"]


def test_items_missing_from_the_file_are_listed_and_left_exactly_as_they_are(
    owner_api,
    store,
):
    source = make_source(store, stock_mode="mine")
    first_import(owner_api, source)
    product = draft("Keten Gömlek")
    product.profile.status = "published"
    product.profile.save()
    raw = re.sub(
        rb'<product id="P2">.*?</product>',
        b"",
        xml_samples.NESTED,
        flags=re.S,
    )
    raw = edit(raw, "199.90", "210.00")
    run = update_run(owner_api, source, raw, ["P1"])
    assert run["missing"] == [{"code": "P2", "title": "Keten Gömlek"}]
    product.refresh_from_db()
    assert product.profile.status == "published"  # not unpublished
    variant = product.children.get()
    assert variant.stockrecords.get().num_in_stock == 2  # not zeroed


def test_one_failing_update_is_listed_and_the_others_still_apply(
    owner_api,
    store,
    monkeypatch,
):
    source = make_source(store)
    first_import(owner_api, source)
    real = catalog.update_product

    def fail_for_the_dress(actor, product, **changes):
        if product.title == "Yazlık Elbise":
            msg = "Eski fiyat satış fiyatından yüksek olmalı."
            raise catalog.UnprocessableError(msg)
        return real(actor, product, **changes)

    monkeypatch.setattr(catalog, "update_product", fail_for_the_dress)
    raw = edit(xml_samples.NESTED, "199.90", "210.00")
    raw = edit(raw, "149.50", "160.00")
    run = update_run(owner_api, source, raw, ["P1", "P2"])
    assert outcomes(run) == {"P1": "failed", "P2": "updated"}
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("199.90")
    assert draft("Keten Gömlek").profile.cost_price == Decimal("160.00")


# --- the brake stops a run ---------------------------------------------------------------


def test_a_tripped_brake_applies_nothing_and_records_why(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source, ["P1"])
    raw = edit(xml_samples.NESTED, "199.90", "90.00")  # the cost price more than halves
    run = update_run(owner_api, source, raw, ["P1", "P2"])  # P2 is new and ticked too
    assert run["status"] == "stopped"
    assert any("maliyet" in reason for reason in run["stopped_reasons"])
    assert run["results"] == []
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("199.90")
    assert not Product.objects.filter(title="Keten Gömlek").exists()
    assert ImportRun.objects.get(pk=run["id"]).finished_at is not None


def test_an_empty_file_stops_a_re_import_and_changes_nothing(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    run = update_run(owner_api, source, b"<catalog><products/></catalog>", [])
    assert run["status"] == "stopped"
    assert "boş" in run["stopped_reasons"][0]
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("199.90")


def test_a_stopped_run_is_audited(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    update_run(owner_api, source, b"<catalog><products/></catalog>", [])
    last = entries(audit.Action.CATALOGUE_IMPORT).order_by("-pk").first()
    assert "durduruldu" in last.summary


def test_a_good_file_after_a_stopped_one_is_applied_normally(owner_api, store):
    source = make_source(store)
    first_import(owner_api, source)
    update_run(owner_api, source, b"<catalog><products/></catalog>", [])
    raw = edit(xml_samples.NESTED, "199.90", "210.00")
    run = update_run(owner_api, source, raw, ["P1"])
    assert run["status"] == "done"
    assert draft("Yazlık Elbise").profile.cost_price == Decimal("210.00")


# --- the Dashboard says why a run was stopped -------------------------------------------

HOME = "/api/admin/home"


def stop_a_run(api, source):
    first_import(api, source)
    return update_run(api, source, b"<catalog><products/></catalog>", [])


def test_a_stopped_run_shows_on_the_owners_home_with_its_reasons(owner_api, store):
    source = make_source(store)
    run = stop_a_run(owner_api, source)
    stops = owner_api.get(HOME).json()["import_stops"]
    assert stops["count"] == 1
    row = stops["rows"][0]
    assert (row["source_id"], row["source"], row["run_id"]) == (
        source.pk,
        "Tedarikçi A",
        run["id"],
    )
    assert "boş" in row["reasons"][0]


def test_a_later_run_of_the_same_source_clears_it(owner_api, store):
    source = make_source(store)
    stop_a_run(owner_api, source)
    raw = edit(xml_samples.NESTED, "199.90", "210.00")
    update_run(owner_api, source, raw, ["P1"])
    assert owner_api.get(HOME).json()["import_stops"]["rows"] == []


def test_each_source_keeps_its_own_stop(owner_api, store):
    first = make_source(store)
    stop_a_run(owner_api, first)
    other = make_source(store, name="Başka kaynak")
    update_run(owner_api, other, xml_samples.NESTED, ["P1"])
    stops = owner_api.get(HOME).json()["import_stops"]
    assert [r["source"] for r in stops["rows"]] == ["Tedarikçi A"]


def test_a_user_who_cannot_import_does_not_see_it(owner_api, api_for, store):
    stop_a_run(owner_api, make_source(store))
    staff_api = api_for(staff_member("Staff"))
    assert staff_api.get(HOME).json().get("import_stops") is None
