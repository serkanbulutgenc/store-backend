# ruff: noqa: PLR2004, F811
"""The Homepage layout: one document of sections, resolved for the Storefront
(GLOSSARY: Homepage layout, Homepage section; ADR 0012; #154)."""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus

import pytest
from django.test import Client
from django.utils import timezone
from oscar.apps.order.models import Order

from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import Banner
from store_backend.catalog.models import Collection
from store_backend.catalog.models import CollectionProduct
from store_backend.catalog.models import CollectionStatus
from store_backend.catalog.models import HomepageLayout
from store_backend.catalog.models import ProductStatus
from store_backend.catalog.tests.test_banners import boss  # noqa: F401
from store_backend.catalog.tests.test_media import make_file
from store_backend.catalog.tests.test_media import post_file
from store_backend.catalog.tests.test_storefront_api import Shop
from store_backend.catalog.tests.test_storefront_api import _sell
from store_backend.services import banners
from store_backend.services import homepage
from store_backend.staff.tests.conftest import api_for  # noqa: F401
from store_backend.staff.tests.conftest import owner  # noqa: F401

pytestmark = pytest.mark.django_db

URL = "/api/store/homepage"


@pytest.fixture
def shop():
    return Shop()


def page() -> dict:
    response = Client().get(URL)
    assert response.status_code == HTTPStatus.OK, response.content
    return response.json()


def ids() -> list[str]:
    return [s["id"] for s in page()["sections"]]


def section(section_id: str) -> dict:
    return next(s for s in page()["sections"] if s["id"] == section_id)


def titles(section_data: dict) -> list[str]:
    return [p["title"] for p in section_data["products"]]


def save(sections: list[dict]) -> None:
    HomepageLayout.objects.update_or_create(pk=1, defaults={"sections": sections})


def test_a_shop_without_a_saved_layout_gets_todays_home_page(client, shop):
    shop.product("Elbise", [(shop.black, "M", 3)])

    assert ids() == ["hero", "recently-viewed", "latest", "best-selling"]
    assert HomepageLayout.objects.get().sections == homepage.default_sections()


def test_the_default_layout_has_the_home_page_blocks_in_order():
    kinds = [(s["id"], s["type"]) for s in homepage.default_sections()]

    assert kinds == [
        ("hero", "slider"),
        ("recently-viewed", "products"),
        ("latest", "products"),
        ("on-sale", "products"),
        ("best-selling", "products"),
        ("categories", "categories"),
    ]
    assert len(homepage.validate(homepage.default_sections())) == 6


def test_recently_viewed_is_left_for_the_browser_to_fill(client, shop):
    shop.product("Elbise", [(shop.black, "M", 3)])

    viewed = section("recently-viewed")

    assert viewed["client_resolved"] is True
    assert viewed["products"] is None


def test_the_product_sections_use_their_own_source(client, shop):
    old = shop.product("Eski", [(shop.black, "M", 3)])
    shop.product("Yeni", [(shop.black, "M", 3)])
    shop.product("İndirimli", [(shop.black, "M", 3)], price="80.00", old_price="100.00")

    assert [section(i)["source"] for i in ("latest", "on-sale", "best-selling")] == [
        "latest",
        "on_sale",
        "best_selling",
    ]
    assert titles(section("latest"))[0] == "İndirimli"
    assert titles(section("on-sale")) == ["İndirimli"]
    assert section("latest")["link"] == "/ara?sort=newest"
    assert old.title in titles(section("best-selling"))


def test_a_section_with_nothing_to_show_is_left_out(client, shop):
    shop.product("Elbise", [(shop.black, "M", 3)])

    assert "on-sale" not in ids()
    assert "categories" not in ids()
    assert "mid-1" not in ids()


def test_a_hidden_section_is_not_shown_but_keeps_its_settings(client, shop):
    shop.product("Elbise", [(shop.black, "M", 3)])
    sections = homepage.default_sections()
    next(s for s in sections if s["id"] == "latest")["visible"] = False
    save(sections)

    assert "latest" not in ids()
    assert HomepageLayout.objects.get().sections[2]["settings"] == {"source": "latest"}


def test_the_count_limits_a_products_section(client, shop):
    for n in range(6):
        shop.product(f"Ürün {n}", [(shop.black, "M", 3)])
    sections = homepage.default_sections()
    next(s for s in sections if s["id"] == "latest")["settings"]["count"] = 4
    save(sections)

    assert len(section("latest")["products"]) == 4


def test_the_order_of_the_saved_layout_is_the_order_shown(client, shop):
    shop.product("Elbise", [(shop.black, "M", 3)])
    sections = homepage.default_sections()
    sections.reverse()
    save(sections)

    assert ids() == ["best-selling", "latest", "recently-viewed", "hero"]


def test_the_slider_shows_the_newest_products_when_nothing_is_picked(client, shop):
    shop.product("Birinci", [(shop.black, "M", 3)])
    shop.product("İkinci", [(shop.black, "M", 3)])

    slider = section("hero")

    assert titles(slider) == ["İkinci", "Birinci"]
    assert slider["banners"] is None


def test_the_slider_shows_the_ana_sayfa_collection_when_it_is_published(client, shop):
    shop.product("Yeni", [(shop.black, "M", 3)])
    picked = shop.product("Seçilmiş", [(shop.black, "M", 3)])
    collection = Collection.objects.create(
        name="Ana sayfa",
        slug="ana-sayfa",
        status=CollectionStatus.PUBLISHED,
    )
    CollectionProduct.objects.create(collection=collection, product=picked, position=1)

    assert titles(section("hero")) == ["Seçilmiş"]


def test_the_picked_categories_fill_the_categories_section(client, shop):
    shop.product("Elbise", [(shop.black, "M", 3)])
    profile = shop.elbise.profile
    profile.show_on_home = True
    profile.save()

    categories = section("categories")["categories"]

    assert [c["slug"] for c in categories] == [shop.elbise.slug]


def test_a_rich_text_section_shows_its_text_and_is_skipped_when_empty(client, shop):
    save(
        [
            {"id": "a", "type": "rich_text", "settings": {"body": "Merhaba"}},
            {"id": "b", "type": "rich_text", "settings": {"body": "  "}},
        ],
    )

    assert section("a")["body"] == "Merhaba"
    assert ids() == ["a"]


def test_an_unknown_section_type_is_refused():
    with pytest.raises(UnprocessableError):
        homepage.validate([{"id": "x", "type": "carousel3d"}])


def test_unknown_settings_are_refused():
    with pytest.raises(UnprocessableError):
        homepage.validate(
            [{"id": "x", "type": "products", "settings": {"colour": "red"}}],
        )


def test_a_count_outside_the_limits_is_refused():
    for count in (3, 25):
        with pytest.raises(UnprocessableError):
            homepage.validate(
                [{"id": "x", "type": "products", "settings": {"count": count}}],
            )


def test_section_ids_must_be_unique():
    with pytest.raises(UnprocessableError):
        homepage.validate(
            [{"id": "x", "type": "slider"}, {"id": "x", "type": "slider"}],
        )


def test_a_layout_holds_at_most_twenty_sections():
    twenty = [{"id": f"s{n}", "type": "slider"} for n in range(20)]

    assert len(homepage.validate(twenty)) == 20
    with pytest.raises(UnprocessableError):
        homepage.validate([*twenty, {"id": "s20", "type": "slider"}])


def test_the_layout_is_a_single_row():
    homepage.get()

    with pytest.raises(Exception):  # noqa: B017, PT011
        HomepageLayout.objects.create(pk=2, sections=[])


# --- Products sources and Categories settings (#157) --------------------------------


def products_section(**settings) -> None:
    save([{"id": "p", "type": "products", "settings": settings}])


def test_best_selling_counts_units_sold_inside_its_window(client, shop):
    old = shop.product("Eski çok satan", [(shop.black, "M", 9)])
    recent = shop.product("Yeni satan", [(shop.black, "M", 9)])
    shop.product("Satılmayan", [(shop.black, "M", 9)])
    _sell(old, 9, "800001")
    _sell(recent, 1, "800002")
    Order.objects.filter(number="800001").update(
        date_placed=timezone.now() - timedelta(days=20),
    )

    products_section(source="best_selling", window=7)
    assert titles(section("p"))[0] == "Yeni satan"

    products_section(source="best_selling", window=30)
    assert titles(section("p"))[:2] == ["Eski çok satan", "Yeni satan"]


def test_best_selling_ignores_cancelled_orders_and_views(client, shop):
    sold = shop.product("Satılan", [(shop.black, "M", 9)])
    cancelled = shop.product("İptal", [(shop.black, "M", 9)])
    _sell(sold, 1, "800003")
    _sell(cancelled, 50, "800004", status="cancelled")

    products_section(source="best_selling", window=90)

    assert titles(section("p"))[0] == "Satılan"


def test_the_best_selling_window_is_seven_thirty_or_ninety_days():
    for window in (7, 30, 90):
        products_section_settings = {"source": "best_selling", "window": window}
        homepage.validate(
            [{"id": "p", "type": "products", "settings": products_section_settings}],
        )
    with pytest.raises(UnprocessableError):
        homepage.validate(
            [{"id": "p", "type": "products", "settings": {"window": 14}}],
        )


def test_the_on_sale_source_lists_only_discounted_products(client, shop):
    shop.product("Normal", [(shop.black, "M", 3)])
    shop.product("İndirimli", [(shop.black, "M", 3)], price="80.00", old_price="100.00")

    products_section(source="on_sale")

    assert titles(section("p")) == ["İndirimli"]


def test_the_latest_source_lists_newest_first(client, shop):
    shop.product("Birinci", [(shop.black, "M", 3)])
    shop.product("İkinci", [(shop.black, "M", 3)])

    products_section(source="latest")

    assert titles(section("p")) == ["İkinci", "Birinci"]


def test_the_category_source_lists_that_category_and_its_children(client, shop):
    shop.product("Elbise 1", [(shop.black, "M", 3)])
    shop.product("Ayakkabı 1", [(shop.black, "M", 3)], category=shop.ayakkabi)

    products_section(source="category", category_id=shop.giyim.pk)
    assert titles(section("p")) == ["Elbise 1"]

    products_section(source="category", category_id=shop.ayakkabi.pk)
    assert titles(section("p")) == ["Ayakkabı 1"]


def test_a_category_source_whose_category_is_gone_is_left_out(client, shop):
    shop.product("Elbise 1", [(shop.black, "M", 3)])
    products_section(source="category", category_id=999_999)

    assert ids() == []


def test_the_category_source_needs_a_category():
    with pytest.raises(UnprocessableError):
        homepage.validate(
            [{"id": "p", "type": "products", "settings": {"source": "category"}}],
        )


def test_hand_picked_products_keep_the_owners_order(client, shop):
    first = shop.product("Birinci", [(shop.black, "M", 3)])
    second = shop.product("İkinci", [(shop.black, "M", 3)])
    shop.product("Seçilmeyen", [(shop.black, "M", 3)])

    products_section(source="hand_picked", product_ids=[second.pk, first.pk])

    assert titles(section("p")) == ["İkinci", "Birinci"]


def test_hand_picked_products_that_are_unpublished_or_sold_out_are_skipped(
    client,
    shop,
):
    fine = shop.product("Satışta", [(shop.black, "M", 3)])
    draft = shop.product("Taslak", [(shop.black, "M", 3)], status=ProductStatus.DRAFT)
    sold_out = shop.product("Tükendi", [(shop.black, "M", 0)])

    products_section(
        source="hand_picked",
        product_ids=[draft.pk, sold_out.pk, fine.pk, 999_999],
    )

    assert titles(section("p")) == ["Satışta"]


def test_a_hand_picked_section_with_nothing_left_is_left_out(client, shop):
    draft = shop.product("Taslak", [(shop.black, "M", 3)], status=ProductStatus.DRAFT)
    products_section(source="hand_picked", product_ids=[draft.pk])

    assert ids() == []


def test_hand_picked_needs_at_least_one_and_no_repeats():
    for picks in ([], [1, 1]):
        with pytest.raises(UnprocessableError):
            homepage.validate(
                [
                    {
                        "id": "p",
                        "type": "products",
                        "settings": {"source": "hand_picked", "product_ids": picks},
                    },
                ],
            )


def test_picked_categories_keep_the_owners_order_and_skip_hidden_ones(client, shop):
    shop.product("Elbise", [(shop.black, "M", 3)])
    hidden = shop.ayakkabi.profile
    hidden.is_hidden = True
    hidden.save()
    save(
        [
            {
                "id": "c",
                "type": "categories",
                "settings": {
                    "source": "picked",
                    "category_ids": [shop.elbise.pk, shop.ayakkabi.pk, shop.giyim.pk],
                },
            },
        ],
    )

    assert [c["slug"] for c in section("c")["categories"]] == [
        shop.elbise.slug,
        shop.giyim.slug,
    ]


def test_picked_categories_need_a_pick():
    with pytest.raises(UnprocessableError):
        homepage.validate(
            [{"id": "c", "type": "categories", "settings": {"source": "picked"}}],
        )


def test_the_home_source_still_lists_the_flagged_categories(client, shop):
    shop.product("Elbise", [(shop.black, "M", 3)])
    profile = shop.elbise.profile
    profile.show_on_home = True
    profile.save()
    save([{"id": "c", "type": "categories", "settings": {"source": "home"}}])

    assert [c["slug"] for c in section("c")["categories"]] == [shop.elbise.slug]


# --- Slider and Banner sources (#158) -----------------------------------------------


def live_banner(boss):
    """A section image whose pictures are ready."""
    response = post_file(boss, "/api/admin/homepage/images", make_file())
    assert response.status_code == HTTPStatus.CREATED, response.content
    image_id = response.json()["id"]
    banners.process_image(image_id, "image")
    return image_id


def slider_section(**settings) -> None:
    save([{"id": "s", "type": "slider", "settings": settings}])


def test_the_slider_shows_the_chosen_banners_in_the_chosen_order(boss, shop):
    first = live_banner(boss)
    second = live_banner(boss)
    live_banner(boss)

    slider_section(source="own", banner_ids=[second, first])

    assert [b["id"] for b in section("s")["banners"]] == [second, first]


def test_a_chosen_banner_outside_its_dates_or_deleted_is_not_shown(boss, shop):
    shown = live_banner(boss)
    expired = live_banner(boss)
    future = live_banner(boss)
    now = timezone.now()
    Banner.objects.filter(pk=expired).update(ends_at=now - timedelta(days=1))
    Banner.objects.filter(pk=future).update(starts_at=now + timedelta(days=1))

    slider_section(source="own", banner_ids=[expired, future, shown, 999_999])

    assert [b["id"] for b in section("s")["banners"]] == [shown]


def test_a_slider_whose_banners_are_all_gone_is_left_out(boss, shop):
    gone = live_banner(boss)
    Banner.objects.filter(pk=gone).update(ends_at=timezone.now() - timedelta(days=1))
    slider_section(source="own", banner_ids=[gone])

    assert ids() == []


def test_the_slider_can_show_a_chosen_collection(client, shop):
    picked = shop.product("Seçilmiş", [(shop.black, "M", 3)])
    shop.product("Başka", [(shop.black, "M", 3)])
    collection = Collection.objects.create(
        name="Yaz",
        slug="yaz",
        status=CollectionStatus.PUBLISHED,
    )
    CollectionProduct.objects.create(collection=collection, product=picked, position=1)

    slider_section(source="collection", collection_id=collection.pk)

    assert titles(section("s")) == ["Seçilmiş"]


def test_a_chosen_collection_that_is_gone_or_unpublished_is_left_out(client, shop):
    product = shop.product("Ürün", [(shop.black, "M", 3)])
    draft = Collection.objects.create(name="Taslak", slug="taslak")
    CollectionProduct.objects.create(collection=draft, product=product, position=1)

    for collection_id in (draft.pk, 999_999):
        slider_section(source="collection", collection_id=collection_id)
        assert ids() == []


def test_the_default_slider_still_falls_back_to_the_newest_products(client, shop):
    shop.product("Birinci", [(shop.black, "M", 3)])
    Collection.objects.create(
        name="Ana sayfa",
        slug="ana-sayfa",
        status=CollectionStatus.PUBLISHED,
    )

    assert titles(section("hero")) == ["Birinci"]


@pytest.mark.parametrize("saved", [{}, {"count": 5}, {"count": 12}])
def test_an_own_slider_shows_the_first_six_slides(boss, shop, saved):
    images = [live_banner(boss) for _ in range(8)]

    slider_section(source="own", banner_ids=images, **saved)

    assert [b["id"] for b in section("s")["banners"]] == images[:6]


def test_a_collection_slider_shows_at_most_six_products(client, shop):
    collection = Collection.objects.create(
        name="Yaz",
        slug="yaz",
        status=CollectionStatus.PUBLISHED,
    )
    for n in range(8):
        product = shop.product(f"Ürün {n}", [(shop.black, "M", 3)])
        CollectionProduct.objects.create(
            collection=collection,
            product=product,
            position=n,
        )

    slider_section(source="collection", collection_id=collection.pk, count=5)

    assert titles(section("s")) == [f"Ürün {n}" for n in range(6)]


def test_the_default_slider_shows_at_most_six_products(client, shop):
    for n in range(8):
        shop.product(f"Ürün {n}", [(shop.black, "M", 3)])

    assert len(titles(section("hero"))) == 6


def test_a_banner_section_can_pick_its_banner(boss, shop):
    live_banner(boss)
    other = live_banner(boss)
    save([{"id": "b", "type": "banner", "settings": {"banner_id": other}}])

    assert [b["id"] for b in section("b")["banners"]] == [other]


def test_a_banner_section_whose_banner_is_outside_its_dates_is_left_out(boss, shop):
    gone = live_banner(boss)
    Banner.objects.filter(pk=gone).update(ends_at=timezone.now() - timedelta(days=1))
    save([{"id": "b", "type": "banner", "settings": {"banner_id": gone}}])

    assert ids() == []


def test_slider_picks_need_a_pick():
    for settings in ({"source": "own"}, {"source": "collection"}):
        with pytest.raises(UnprocessableError):
            homepage.validate([{"id": "s", "type": "slider", "settings": settings}])
