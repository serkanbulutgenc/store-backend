"""Every place that names a Variant shows its Option values (store-infra#350).

The shop's Variants also carry a material Option (Kumaş), and the Renk value is renamed
on the Option value alone, so a screen or email that still reads the Colour and size
columns says "Siyah" and leaves the fabric out.
"""

from __future__ import annotations

from http import HTTPStatus

import pytest
from oscar.apps.catalogue.models import ProductClass
from oscar.apps.order.models import Order

from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionMeaning
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.catalog.models import VariantOptionValue
from store_backend.messaging.models import Message
from store_backend.services import catalog
from store_backend.services import stock
from store_backend.services import stock_alerts
from store_backend.shop.models import StockAlert
from store_backend.shop.tests.conftest import Guest
from store_backend.shop.tests.test_checkout import LINES
from store_backend.shop.tests.test_returns import LINK
from store_backend.shop.tests.test_returns import place

pytestmark = pytest.mark.django_db

WHAT = "Gece, M, Pamuk"


@pytest.fixture
def fabric(shop):
    """Giyim gets a Kumaş Option: the Variants are Pamuk, and Siyah reads Gece."""
    product, variants = shop
    OptionValue.objects.filter(option__name="Renk", name="Siyah").update(name="Gece")
    option = Option.objects.create(name="Kumaş", meaning=OptionMeaning.MATERIAL)
    pamuk = OptionValue.objects.create(option=option, name="Pamuk", code="PMK")
    ClassOption.objects.create(
        product_class=product.product_class,
        option=option,
        position=2,
    )
    for variant in variants.values():
        VariantOptionValue.objects.create(
            variant=variant.variant_profile,
            option=option,
            value=pamuk,
        )
    return variants


def line_values(options):
    return [(o["name"], o["value"]) for o in options]


def test_basket_lines_name_every_option_in_the_classes_order(fabric):
    guest = Guest()

    body = guest.post(LINES, {"variant_id": fabric["M"].pk}).json()

    assert line_values(body["lines"][0]["options"]) == [
        ("Renk", "Gece"),
        ("Beden", "M"),
        ("Kumaş", "Pamuk"),
    ]
    swatches = [o["hex_code"] for o in body["lines"][0]["options"]]
    assert swatches == ["#000000", None, None]


def test_an_order_line_saves_every_option_it_was_sold_with(fabric):
    placed = place(fabric["M"])

    line = Order.objects.get(number=placed["number"]).lines.get()

    assert [(o.name, o.value, o.meaning) for o in line.saved_options.all()] == [
        ("Renk", "Gece", "colour"),
        ("Beden", "M", "size"),
        # A material has no meaning a screen or report reads.
        ("Kumaş", "Pamuk", ""),
    ]


def test_the_order_views_list_every_saved_option(fabric):
    placed = place(fabric["M"])

    tracked = Guest().get(f"{LINK}/{placed['tracking_token']}").json()["lines"][0]
    confirmation = placed["lines"][0]

    for line in (tracked, confirmation):
        assert line_values(line["options"]) == [
            ("Renk", "Gece"),
            ("Beden", "M"),
            ("Kumaş", "Pamuk"),
        ]


def test_order_emails_say_what_was_ordered(fabric):
    place(fabric["M"])

    body = Message.objects.filter(template="order_placed").first().body_text

    assert f"Elbise ({WHAT}) x 2" in body


def test_stock_alert_emails_say_which_variant(fabric, owner):
    sold_out = fabric["L"]
    alert = StockAlert.objects.create(
        email="ayse@example.com",
        variant=sold_out,
        notice_version="1",
        confirm_token="t",  # noqa: S106
        confirmed_at=None,
        expires_at="2999-01-01T00:00:00Z",
    )
    stock_alerts._send_confirm(alert, sold_out)  # noqa: SLF001
    confirm = Message.objects.get(template="stock_alert_confirm")
    assert "Gece, L, Pamuk" in confirm.body_text

    StockAlert.objects.update(confirmed_at="2026-01-01T00:00:00Z")
    stock.adjust(owner, sold_out, delta=3, reason="sayım")
    back = Message.objects.get(template="stock_alert_back")
    assert "Gece, L, Pamuk" in back.body_text


def test_the_low_stock_digest_and_lists_say_which_variant(fabric, owner):
    stock.send_low_stock_digest()
    digest = Message.objects.get(template="low_stock_digest")
    assert "Elbise (Gece, L, Pamuk)" in digest.body_text

    from store_backend.services import catalog_views  # noqa: PLC0415
    from store_backend.services import home  # noqa: PLC0415

    low = stock.low_stock_variants().first()
    assert line_values(catalog_views.low_stock_dict(low)["options"]) == [
        ("Renk", "Gece"),
        ("Beden", "L"),
        ("Kumaş", "Pamuk"),
    ]
    assert line_values(home.low_stock()["rows"][0]["options"])[2] == ("Kumaş", "Pamuk")


def test_the_pre_information_names_the_variant_by_its_options(fabric):
    place(fabric["M"])

    texts = " ".join(
        m.body_text for m in Message.objects.filter(template="order_placed")
    )
    assert "Pamuk" in texts


def test_search_finds_a_product_by_any_option_value(fabric, client):
    product = fabric["M"].parent
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
    )
    # Reindexing runs when a Variant's value is saved.
    other = OptionValue.objects.get(name="Pamuk")
    other.name = "Kadife"
    other.save()
    VariantOptionValue.objects.filter(value=other).first().save()

    response = client.get("/api/store/products", {"q": "kadife"})

    assert response.status_code == HTTPStatus.OK
    assert [i["title"] for i in response.json()["items"]] == ["Elbise"]


def test_wrong_size_is_offered_only_for_a_class_with_a_size_option(shop):
    one_size = catalog.create_product(
        title="Çanta",
        product_class=ProductClass.objects.get(name="Aksesuar"),
        category=catalog.create_category("Çantalar"),
        shelf_price="100.00",
    )
    bag = catalog.create_variant(
        one_size,
        colour=shop[1]["M"].variant_profile.colour,
        size="Tek Ebat",
        stock=5,
    )
    ProductProfile.objects.filter(product=one_size).update(
        status=ProductStatus.PUBLISHED,
    )

    dress = place(shop[1]["M"])
    bags = place(bag)

    def offered(placed):
        tracked = Guest().get(f"{LINK}/{placed['tracking_token']}").json()
        return [line["offers_wrong_size"] for line in tracked["lines"]]

    assert offered(dress) == [True]
    assert offered(bags) == [False]
