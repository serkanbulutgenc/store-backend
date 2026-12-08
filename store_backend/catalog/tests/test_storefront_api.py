# ruff: noqa: PLR2004
from __future__ import annotations

from http import HTTPStatus

import pytest
from django.contrib.auth import get_user_model
from oscar.apps.catalogue.models import ProductClass
from oscar.apps.order.models import Line
from oscar.apps.order.models import Order
from oscar.apps.partner.models import StockRecord

from store_backend.catalog.models import CategoryProfile
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.services import catalog
from store_backend.shop.models import Review

pytestmark = pytest.mark.django_db

URL = "/api/store/products"


class Shop:
    def __init__(self):
        self.giyim = catalog.create_category("Giyim")
        self.elbise = catalog.create_category("Elbise", self.giyim)
        self.ayakkabi = catalog.create_category("Ayakkabı")
        self.black = catalog.create_colour("Siyah", "#000000")
        self.red = catalog.create_colour("Kırmızı", "#FF0000")
        self.blue = catalog.create_colour("Mavi", "#0000FF")

    def product(  # noqa: PLR0913
        self,
        title,
        variants,
        *,
        category=None,
        price="100.00",
        old_price=None,
        brand=None,
        status=ProductStatus.PUBLISHED,
        klass="Giyim",
    ):
        product = catalog.create_product(
            title=title,
            product_class=ProductClass.objects.get(name=klass),
            category=category or self.elbise,
            shelf_price=price,
            old_price=old_price,
            brand=brand,
        )
        for colour, size, stock in variants:
            catalog.create_variant(
                product,
                colour=colour,
                size=size,
                stock=stock,
            )
        ProductProfile.objects.filter(product=product).update(status=status)
        return product


@pytest.fixture
def shop():
    return Shop()


def get(client, **params):
    response = client.get(URL, params)
    assert response.status_code == HTTPStatus.OK, response.content
    return response.json()


def titles(data):
    return [item["title"] for item in data["items"]]


def counts(facet, key):
    return {row[key]: row["count"] for row in facet}


def test_list_is_public_and_returns_cards(client, shop):
    product = shop.product(
        "Yazlık Elbise",
        [(shop.black, "M", 3), (shop.red, "S", 2)],
        price="199.90",
        old_price="249.90",
    )
    ProductPhoto.objects.create(
        product=product,
        original="o.jpg",
        width=1200,
        height=900,
        is_primary=True,
        status="ready",
        derivatives=[
            {"width": 800, "name": "b.webp"},
            {"width": 400, "name": "a.webp"},
        ],
    )

    data = get(client)

    assert data["total"] == 1
    assert data["page"] == 1
    assert data["page_size"] == 24
    card = data["items"][0]
    assert card["slug"] == "yazlik-elbise"
    assert card["price"] == "199.90"
    assert card["old_price"] == "249.90"
    assert card["sold_out"] is False
    assert [s["width"] for s in card["image"]["sizes"]] == [400, 800]
    assert card["image"]["alt"] == "Yazlık Elbise"
    assert {c["name"] for c in card["colours"]} == {"Siyah", "Kırmızı"}


def test_draft_and_archived_products_are_hidden(client, shop):
    shop.product("Taslak", [(shop.black, "M", 1)], status=ProductStatus.DRAFT)
    shop.product("Arşiv", [(shop.black, "M", 1)], status=ProductStatus.ARCHIVED)
    shop.product("Yayında", [(shop.black, "M", 1)])

    assert titles(get(client)) == ["Yayında"]


def test_product_page_404s_for_draft_archived_and_unknown(client, shop):
    shop.product("Taslak", [(shop.black, "M", 1)], status=ProductStatus.DRAFT)
    shop.product("Arşiv", [(shop.black, "M", 1)], status=ProductStatus.ARCHIVED)

    for slug in ("taslak", "arsiv", "yok"):
        response = client.get(f"{URL}/{slug}")
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert response.json()["code"] == "not_found"


def test_product_page_has_variants_stock_state_and_breadcrumbs(client, shop):
    shop.product(
        "Elbise",
        [(shop.black, "M", 1), (shop.black, "L", 0), (shop.red, "M", 10)],
    )

    data = client.get(f"{URL}/elbise").json()

    assert [b["slug"] for b in data["breadcrumbs"]] == ["giyim", "elbise"]
    by_key = {(v["colour"]["name"], v["size"]): v for v in data["variants"]}
    assert by_key[("Siyah", "M")]["remaining"] == 1
    assert by_key[("Siyah", "L")]["in_stock"] is False
    assert by_key[("Kırmızı", "M")]["remaining"] is None
    assert data["is_hygiene"] is False


def test_sold_out_products_are_marked_sorted_last_and_hidden_by_the_stock_toggle(
    client,
    shop,
):
    shop.product("Biten", [(shop.black, "M", 0)])
    shop.product("Var", [(shop.black, "M", 5)])

    default = get(client)
    assert titles(default) == ["Var"]

    everything = get(client, in_stock=False)
    assert titles(everything) == ["Var", "Biten"]
    assert everything["items"][1]["sold_out"] is True


def test_reserved_units_do_not_count_as_available(client, shop):
    product = shop.product("Rezerve", [(shop.black, "M", 2)])
    StockRecord.objects.filter(product__parent=product).update(num_allocated=2)

    assert titles(get(client)) == []
    assert get(client, in_stock=False)["items"][0]["sold_out"] is True


def test_category_page_includes_child_categories(client, shop):
    shop.product("Elbise A", [(shop.black, "M", 1)])
    shop.product("Bot", [(shop.black, "M", 1)], category=shop.ayakkabi)

    assert titles(get(client, category="giyim")) == ["Elbise A"]
    assert titles(get(client, category="elbise")) == ["Elbise A"]
    assert titles(get(client, category="ayakkabi")) == ["Bot"]
    assert client.get(URL, {"category": "yok"}).status_code == HTTPStatus.NOT_FOUND


def test_colour_and_size_filters_need_one_variant_to_satisfy_both(client, shop):
    # Black exists in M and red exists in L, but nothing is black AND L.
    shop.product("Karışık", [(shop.black, "M", 2), (shop.red, "L", 2)])
    shop.product("Siyah L", [(shop.black, "L", 2)])

    both = get(client, colour=shop.black.pk, size="L")
    assert titles(both) == ["Siyah L"]
    assert sorted(titles(get(client, colour=shop.black.pk))) == ["Karışık", "Siyah L"]
    assert sorted(titles(get(client, size="L"))) == ["Karışık", "Siyah L"]


def test_colour_filter_ignores_variants_that_are_out_of_stock(client, shop):
    shop.product("Biten siyah", [(shop.black, "M", 0), (shop.red, "M", 3)])

    assert titles(get(client, colour=shop.black.pk)) == []
    assert titles(get(client, colour=shop.black.pk, in_stock=False)) == ["Biten siyah"]


def test_brand_and_price_range_filters(client, shop):
    nike = catalog.create_brand("Nike")
    shop.product("Ucuz", [(shop.black, "M", 1)], price="50.00", brand=nike)
    shop.product("Pahalı", [(shop.black, "M", 1)], price="500.00")

    assert titles(get(client, brand=nike.pk)) == ["Ucuz"]
    assert titles(get(client, price_min="100")) == ["Pahalı"]
    assert titles(get(client, price_max="100")) == ["Ucuz"]
    assert sorted(titles(get(client, price_min="50", price_max="500"))) == [
        "Pahalı",
        "Ucuz",
    ]


def test_sorting(client, shop):
    shop.product("A", [(shop.black, "M", 1)], price="300.00")
    shop.product("B", [(shop.black, "M", 1)], price="100.00")
    shop.product("C", [(shop.black, "M", 1)], price="200.00")

    assert titles(get(client)) == ["C", "B", "A"]
    assert titles(get(client, sort="price_asc")) == ["B", "C", "A"]
    assert titles(get(client, sort="price_desc")) == ["A", "C", "B"]


def test_sort_by_name_uses_turkish_order_and_keeps_sold_out_last(client, shop):
    for title in ["Çanta", "Ceket", "Ilık", "Işık", "Zeytin"]:
        shop.product(title, [(shop.black, "M", 1)])
    shop.product("Aba", [(shop.black, "M", 0)])

    # Turkish: c < ç, ı < i... "Ilık" (I = ı) sorts before "Işık"; sold out stays last.
    assert titles(get(client, sort="name_asc", in_stock="false")) == [
        "Ceket",
        "Çanta",
        "Ilık",
        "Işık",
        "Zeytin",
        "Aba",
    ]


def test_sort_by_rating_puts_unrated_last_and_breaks_ties_by_newest(client, shop):
    users = [
        get_user_model().objects.create_user(email=f"u{i}@example.com", password="x")  # noqa: S106
        for i in range(2)
    ]
    low = shop.product("Düşük", [(shop.black, "M", 1)])
    high = shop.product("Yüksek", [(shop.black, "M", 1)])
    shop.product("Puansız", [(shop.black, "M", 1)])
    for user in users:
        Review.objects.create(user=user, product=low, stars=2)
        Review.objects.create(user=user, product=high, stars=5)

    assert titles(get(client, sort="rating_desc")) == ["Yüksek", "Düşük", "Puansız"]


def test_on_sale_filter_keeps_only_products_with_an_old_price(client, shop):
    shop.product("İndirimli", [(shop.black, "M", 1)], price="80.00", old_price="100.00")
    shop.product("Normal", [(shop.black, "M", 1)])

    assert titles(get(client, on_sale="true")) == ["İndirimli"]
    assert titles(get(client)) == ["Normal", "İndirimli"]


def _sell(product, quantity, number, status="Pending"):
    variant = product.children.get()
    order = Order.objects.create(
        number=number,
        status=status,
        total_incl_tax=1,
        total_excl_tax=1,
    )
    Line.objects.create(
        order=order,
        product=variant,
        title="x",
        partner_name="p",
        partner_sku="s",
        stockrecord=variant.stockrecords.get(),
        quantity=quantity,
        num_allocated=quantity,
        line_price_incl_tax=1,
        line_price_excl_tax=1,
        line_price_before_discounts_incl_tax=1,
        line_price_before_discounts_excl_tax=1,
        unit_price_incl_tax=1,
        unit_price_excl_tax=1,
    )


def test_sort_by_popular_counts_units_sold_and_ignores_cancelled_orders(client, shop):
    few = shop.product("Az", [(shop.black, "M", 9)])
    many = shop.product("Çok", [(shop.black, "M", 9)])
    shop.product("Hiç", [(shop.black, "M", 9)])
    cancelled = shop.product("İptal", [(shop.black, "M", 9)])
    _sell(few, 1, "700001")
    _sell(many, 5, "700002")
    _sell(cancelled, 50, "700003", status="cancelled")

    assert titles(get(client, sort="popular")) == ["Çok", "Az", "İptal", "Hiç"]


def test_variant_price_override_drives_price_and_hides_old_price(client, shop):
    product = shop.product(
        "Farklı",
        [(shop.black, "M", 1), (shop.red, "M", 1)],
        price="200.00",
        old_price="250.00",
    )
    variant = product.children.filter(variant_profile__colour=shop.red).get()
    catalog.update_variant(None, variant, price_override="150.00")

    card = get(client)["items"][0]
    assert card["price"] == "150.00"
    assert card["old_price"] is None
    assert titles(get(client, price_max="160")) == ["Farklı"]


def test_search_with_turkish_letters_and_typos(client, shop):
    shop.product("Işıklı Gömlek", [(shop.black, "M", 1)], category=shop.ayakkabi)
    shop.product("İpek Elbise", [(shop.black, "M", 1)])

    assert titles(get(client, q="isikli")) == ["Işıklı Gömlek"]
    assert titles(get(client, q="IŞIKLI GÖMLEK")) == ["Işıklı Gömlek"]
    assert titles(get(client, q="ipek")) == ["İpek Elbise"]
    assert titles(get(client, q="elbse")) == ["İpek Elbise"]
    assert titles(get(client, q="pantolon")) == []


def test_search_orders_by_relevance_and_combines_with_filters(client, shop):
    shop.product("Mavi Etek", [(shop.black, "M", 1)])
    shop.product("Mavi Elbise Mavi", [(shop.blue, "S", 1)])

    data = get(client, q="mavi elbise", sort="relevance")
    assert titles(data)[0] == "Mavi Elbise Mavi"
    assert titles(get(client, q="mavi", size="M")) == ["Mavi Etek"]


def test_facet_counts_follow_the_other_filters(client, shop):
    nike = catalog.create_brand("Nike")
    adidas = catalog.create_brand("Adidas")
    shop.product("P1", [(shop.black, "M", 1), (shop.red, "L", 1)], brand=nike)
    shop.product("P2", [(shop.black, "M", 1), (shop.black, "L", 1)], brand=adidas)
    shop.product("P3", [(shop.red, "S", 1)], brand=nike, price="400.00")

    unfiltered = get(client)["facets"]
    assert counts(unfiltered["colours"], "name") == {"Siyah": 2, "Kırmızı": 2}
    assert counts(unfiltered["sizes"], "size") == {"S": 1, "M": 2, "L": 2}
    assert counts(unfiltered["brands"], "name") == {"Nike": 2, "Adidas": 1}
    assert unfiltered["price"] == {"min": "100.00", "max": "400.00"}

    # Colour red: other dimensions shrink; the colour facet keeps its own alternatives.
    red = get(client, colour=shop.red.pk)["facets"]
    assert counts(red["colours"], "name") == {"Siyah": 2, "Kırmızı": 2}
    assert counts(red["sizes"], "size") == {"L": 1, "S": 1}
    assert counts(red["brands"], "name") == {"Nike": 2}

    # Size L narrows colours (red L is P1 only), and the size facet stays whole.
    large = get(client, size="L")["facets"]
    assert counts(large["colours"], "name") == {"Siyah": 1, "Kırmızı": 1}
    assert counts(large["sizes"], "size") == {"S": 1, "M": 2, "L": 2}
    assert counts(large["brands"], "name") == {"Adidas": 1, "Nike": 1}

    # Brand facet ignores the brand filter itself but respects colour.
    nike_black = get(client, brand=nike.pk, colour=shop.black.pk)["facets"]
    assert counts(nike_black["brands"], "name") == {"Nike": 1, "Adidas": 1}
    assert counts(nike_black["colours"], "name") == {"Siyah": 1, "Kırmızı": 2}


def test_facets_respect_search_and_category(client, shop):
    shop.product("Mavi Elbise", [(shop.blue, "M", 1)])
    shop.product("Bot", [(shop.black, "M", 1)], category=shop.ayakkabi)

    facets = get(client, category="giyim")["facets"]
    assert counts(facets["colours"], "name") == {"Mavi": 1}
    facets = get(client, q="bot")["facets"]
    assert counts(facets["colours"], "name") == {"Siyah": 1}


def test_paging_is_24_per_page(client, shop):
    for i in range(30):
        shop.product(f"Ürün {i:02d}", [(shop.black, "M", 1)])

    first = get(client)
    second = get(client, page=2)

    assert first["total"] == 30
    assert len(first["items"]) == 24
    assert len(second["items"]) == 6
    assert not set(titles(first)) & set(titles(second))


def test_invalid_sort_is_rejected(client, shop):
    assert (
        client.get(URL, {"sort": "zzz"}).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    )


def test_list_query_count_does_not_grow_with_the_page(
    client,
    shop,
    django_assert_max_num_queries,
):
    for i in range(12):
        shop.product(f"Ürün {i}", [(shop.black, "M", 1), (shop.red, "L", 1)])

    with django_assert_max_num_queries(20):
        get(client)


def test_category_tree_is_public_and_two_level_by_default(client, shop):
    response = client.get("/api/store/categories")
    assert response.status_code == HTTPStatus.OK
    assert response.json() == [
        {
            "name": "Giyim",
            "slug": shop.giyim.slug,
            "child_count": 1,
            "image_url": None,
            "children": [
                {
                    "name": "Elbise",
                    "slug": shop.elbise.slug,
                    "child_count": 0,
                    "image_url": None,
                    "children": [],
                },
            ],
        },
        {
            "name": "Ayakkabı",
            "slug": shop.ayakkabi.slug,
            "child_count": 0,
            "image_url": None,
            "children": [],
        },
    ]


def test_category_tree_carries_the_thumbnail_once_the_image_is_ready(client, shop):
    derivatives = [
        {"name": "c/big.webp", "width": 800},
        {"name": "c/s.webp", "width": 400},
    ]
    CategoryProfile.objects.filter(category=shop.elbise).update(
        image_status=CategoryProfile.ImageStatus.READY,
        image_derivatives=derivatives,
    )
    CategoryProfile.objects.filter(category=shop.ayakkabi).update(
        image_status=CategoryProfile.ImageStatus.PROCESSING,
        image_derivatives=derivatives,
    )

    tree = client.get("/api/store/categories").json()

    assert tree[0]["children"][0]["image_url"].endswith("c/s.webp")
    assert tree[1]["image_url"] is None


def test_old_slug_resolves_to_the_product_at_its_current_slug(client, shop):
    product = shop.product("Elbise", [(shop.black, "M", 1)])
    old = product.profile.slug
    catalog.rename_slug(product, "yeni-elbise")

    response = client.get(f"{URL}/{old}")

    assert response.status_code == HTTPStatus.OK
    assert response.json()["slug"] == "yeni-elbise"


def test_old_slug_of_an_unpublished_product_is_not_found(client, shop):
    product = shop.product("Elbise", [(shop.black, "M", 1)])
    old = product.profile.slug
    catalog.rename_slug(product, "yeni-elbise")
    ProductProfile.objects.filter(product=product).update(status=ProductStatus.DRAFT)

    assert client.get(f"{URL}/{old}").status_code == HTTPStatus.NOT_FOUND


def test_robots_txt_disallows_private_paths_and_links_the_sitemap(client):
    response = client.get("/robots.txt", headers={"x-forwarded-host": "aura.example"})

    body = response.content.decode()
    assert response.status_code == HTTPStatus.OK
    assert response["content-type"].startswith("text/plain")
    for path in ("/admin", "/sepet", "/odeme", "/hesap", "/siparis-takip", "/api"):
        for address in (path, f"{path}/x", f"{path}?x=1"):
            assert robots_blocks(body, address), address
    assert "Sitemap: http://aura.example/sitemap.xml" in body


@pytest.mark.parametrize(
    "path",
    ["/odeme-yontemleri", "/sepet-2", "/api-bilgisi", "/hesap-bilgisi"],
)
def test_robots_txt_allows_a_page_whose_address_only_starts_like_a_private_one(
    client,
    path,
):
    body = client.get("/robots.txt").content.decode()

    assert not robots_blocks(body, path)


def robots_blocks(body: str, path: str) -> bool:
    """As crawlers read a `Disallow`: a prefix of the path, or with `$` all of it."""
    rules = [
        line.removeprefix("Disallow: ")
        for line in body.splitlines()
        if line.startswith("Disallow: ")
    ]
    return any(
        path == rule[:-1] if rule.endswith("$") else path.startswith(rule)
        for rule in rules
    )


def test_sitemap_lists_published_products_and_categories_only(client, shop):
    shop.product("Elbise", [(shop.black, "M", 1)])
    shop.product("Taslak", [(shop.black, "M", 1)], status=ProductStatus.DRAFT)

    response = client.get("/sitemap.xml", headers={"x-forwarded-proto": "https"})

    body = response.content.decode()
    assert response.status_code == HTTPStatus.OK
    assert "/urun/elbise</loc><lastmod>" in body
    assert "taslak" not in body
    assert "/kategori/giyim</loc>" in body
    assert "<loc>https://testserver/</loc>" in body


def test_product_page_lists_every_colour_and_says_which_are_sold_out(client, shop):
    shop.product(
        "Elbise",
        [(shop.black, "M", 0), (shop.black, "L", 2), (shop.red, "M", 0)],
    )

    data = client.get(f"{URL}/elbise").json()

    assert [(c["name"], c["sold_out"]) for c in data["colours"]] == [
        ("Kırmızı", True),
        ("Siyah", False),
    ]


def test_a_sold_out_product_page_lists_all_its_colours_as_sold_out(client, shop):
    shop.product("Elbise", [(shop.black, "M", 0), (shop.red, "M", 0)])

    data = client.get(f"{URL}/elbise").json()

    assert [(c["name"], c["sold_out"]) for c in data["colours"]] == [
        ("Kırmızı", True),
        ("Siyah", True),
    ]


def test_a_card_still_lists_only_the_colours_in_stock(client, shop):
    shop.product("Elbise", [(shop.black, "M", 2), (shop.red, "M", 0)])

    (card,) = get(client)["items"]

    assert [c["name"] for c in card["colours"]] == ["Siyah"]
