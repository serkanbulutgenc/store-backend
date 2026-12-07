# ruff: noqa: EM101
"""XML import: matching a file's values, the preview, and creating draft Products."""

from __future__ import annotations

import io
import re
from decimal import Decimal
from http import HTTPStatus

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from oscar.apps.catalogue.models import Product
from PIL import Image

from store_backend.catalog.models import Brand
from store_backend.catalog.models import ImportRun
from store_backend.catalog.models import ImportSource
from store_backend.catalog.tests import xml_samples
from store_backend.catalog.tests.test_import_sources import NESTED_MAPPING
from store_backend.services import audit
from store_backend.services import catalog
from store_backend.services import media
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


def make_source(store, **changes) -> ImportSource:
    values = {
        "name": "Tedarikçi A",
        "shape": "nested",
        "item_path": PRODUCT,
        "variant_path": VARIANT,
        "mapping": {
            **NESTED_MAPPING,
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
        "colour_matches": {"Kırmızı": store["red"].pk, "Mavi": store["blue"].pk},
        "size_matches": {},
    }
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
    assert body["counts"] == {"new": 2, "linked": 0, "known": 0, "skipped": 0}
    first = items["P1"]
    assert first["status"] == "new"
    assert first["title"] == "Yazlık Elbise"
    assert first["category"] == "Elbise"
    assert first["product_class"] == "Kaynak giyim"
    assert first["price"] == "199.90"
    assert first["brand"] == "Moda"
    assert first["brand_is_new"] is True
    assert [v["code"] for v in first["variants"]] == ["P1-K-M", "P1-K-L"]
    assert first["variants"][0]["colour"] == "Kırmızı"
    assert first["variants"][0]["size"] == "M"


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
    assert body["values"]["colours"] == [
        {"value": "Kırmızı", "count": 2, "matched": False},
        {"value": "Mavi", "count": 1, "matched": False},
    ]
    # M is already one of the store's sizes; L too.
    assert body["values"]["sizes"] == [
        {"value": "M", "count": 2, "matched": True},
        {"value": "L", "count": 1, "matched": True},
    ]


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
    assert body["counts"]["skipped"] == 2  # noqa: PLR2004
    assert items["P1"]["status"] == "skipped"
    assert "Kadın > Elbise" in items["P1"]["reasons"][0]


def test_an_unmatched_colour_skips_only_its_item(owner_api, store):
    source = make_source(store, colour_matches={"Mavi": store["blue"].pk})
    _, items = preview(owner_api, source)
    assert items["P1"]["status"] == "skipped"
    assert "Kırmızı" in " ".join(items["P1"]["reasons"])
    assert items["P2"]["status"] == "new"


def test_a_size_must_be_matched_or_already_one_of_the_classs_sizes(owner_api, store):
    raw = xml_samples.NESTED.replace(b"<size>M</size>", b"<size>Medium</size>", 1)
    _, items = preview(owner_api, make_source(store), raw)
    assert items["P1"]["status"] == "skipped"
    assert "Medium" in " ".join(items["P1"]["reasons"])
    source = make_source(store, name="B", size_matches={"Medium": "M"})
    _, items = preview(owner_api, source, raw)
    assert items["P1"]["status"] == "new"
    assert items["P1"]["variants"][0]["size"] == "M"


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
    assert variant.stockrecords.get().num_in_stock == 5  # noqa: PLR2004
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
    real = catalog.create_variant

    def fail_on_the_large_size(product, *, size, **rest):
        if product.title == "Yazlık Elbise" and size == "L":
            msg = "Bu barkod zaten kullanılıyor."
            raise catalog.ConflictError(msg, code="barcode_taken")
        return real(product, size=size, **rest)

    monkeypatch.setattr(catalog, "create_variant", fail_on_the_large_size)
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
    assert items["P1"]["photo_count"] == 3  # noqa: PLR2004
    assert items["P2"]["photo_count"] == 0


def test_photos_are_downloaded_and_stored_by_the_store(owner_api, store, web):
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert run["status"] == "done"
    photos = photos_of("Yazlık Elbise")
    assert len(photos) == 2  # noqa: PLR2004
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
    assert len(run["results"][0]["photo_problems"]) == 2  # noqa: PLR2004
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
    assert len(run["results"][0]["photo_problems"]) == 2  # noqa: PLR2004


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
    assert len(photos_of("Yazlık Elbise")) == 2  # noqa: PLR2004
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

    monkeypatch.setattr(catalog, "create_variant", refuse)
    source = make_source(store)
    run = run_of(owner_api, source, start(owner_api, source, ["P1"])["id"])
    assert run["results"][0]["outcome"] == "failed"
    assert web.calls == []
