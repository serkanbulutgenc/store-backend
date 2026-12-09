"""A Product's sitemap date and its stock (store-infra#299): it moves when a Variant
sells out or comes back, not for other changes in the count."""

from http import HTTPStatus

import pytest
from oscar.apps.order.models import Order

from store_backend.catalog.tests.test_sitemap import OLD
from store_backend.catalog.tests.test_sitemap import backdate
from store_backend.catalog.tests.test_sitemap import dated
from store_backend.catalog.tests.test_sitemap import today
from store_backend.services import stock
from store_backend.shop.tests.test_orders import act
from store_backend.shop.tests.test_returns import place

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff(staff_user, api_for):
    return api_for(staff_user)


@pytest.fixture
def variant(shop):
    """The "M" Variant: 5 units."""
    product, variants = shop
    backdate(product)
    return variants["M"]


def adjust(owner, variant, delta):
    stock.adjust(owner, variant, delta=delta, reason="Sayım")


def test_an_adjustment_that_sells_a_variant_out_or_brings_it_back(owner, variant):
    adjust(owner, variant, -5)
    assert dated() == today()

    backdate(variant.parent)
    adjust(owner, variant, 3)
    assert dated() == today()


def test_an_adjustment_that_keeps_it_in_stock_leaves_the_date(owner, variant):
    adjust(owner, variant, -4)
    adjust(owner, variant, 10)

    assert dated() == OLD


def test_an_order_for_the_last_units_moves_the_date(variant):
    place(variant, quantity=5)

    assert dated() == today()


def test_an_order_that_leaves_stock_and_its_shipping_leave_the_date(staff, variant):
    number = place(variant, quantity=2)["number"]
    paid = act(staff, number, "pay", {"amount": "200.00"})
    assert paid.status_code == HTTPStatus.OK, paid.content
    shipped = act(staff, number, "ship", {"carrier": "Aras", "tracking_number": "1"})
    assert shipped.status_code == HTTPStatus.OK, shipped.content

    assert dated() == OLD


def test_cancelling_the_order_that_sold_it_out_moves_the_date(staff, variant):
    number = place(variant, quantity=5)["number"]
    backdate(variant.parent)

    cancelled = act(staff, number, "cancel", {"reason": "Vazgeçti"})

    assert cancelled.status_code == HTTPStatus.OK, cancelled.content
    assert dated() == today()


def test_a_return_that_brings_a_sold_out_variant_back_moves_the_date(owner, variant):
    number = place(variant, quantity=5)["number"]
    backdate(variant.parent)
    line = Order.objects.get(number=number).lines.get()

    stock.restock(owner, [(line, 1)], reason="İade")

    assert dated() == today()
