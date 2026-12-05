# ruff: noqa: F811
"""Bulk mark paid, ship and deliver (ADR 0015): one result per Order."""

from http import HTTPStatus

import pytest
from django.contrib.auth.models import Permission

from store_backend.messaging.models import Message
from store_backend.shop.tests.test_orders import ORDERS
from store_backend.shop.tests.test_orders import act
from store_backend.shop.tests.test_orders import audit_actions
from store_backend.shop.tests.test_orders import order_state
from store_backend.shop.tests.test_orders import pay
from store_backend.shop.tests.test_orders import place
from store_backend.shop.tests.test_orders import staff  # noqa: F401
from store_backend.shop.tests.test_orders import transfer  # noqa: F401

pytestmark = pytest.mark.django_db

BULK_PAY = f"{ORDERS}/bulk/pay"


@pytest.fixture
def two(shop):
    return [place(shop[1]["M"]), place(shop[1]["M"])]


def results(response):
    assert response.status_code == HTTPStatus.OK, response.content
    return {r["number"]: (r["outcome"], r["code"]) for r in response.json()}


def test_a_wrong_amount_fails_that_order_and_pays_the_others(two, staff):
    good, bad = two

    response = staff.post(
        BULK_PAY,
        {
            "items": [
                {"number": bad, "amount": "1.00"},
                {"number": good, "amount": "200.00"},
                {"number": "999999999", "amount": "200.00"},
            ],
        },
    )

    assert results(response) == {
        bad: ("failed", "validation_error"),
        good: ("ok", None),
        "999999999": ("failed", "not_found"),
    }
    assert order_state(good) == ("preparing", "paid")
    assert order_state(bad) == ("new", "unpaid")
    assert audit_actions(good) == ["mark_paid"]
    assert audit_actions(bad) == []


@pytest.mark.parametrize(
    "numbers",
    [[], [str(n) for n in range(101)], ["100001", "100001"]],
    ids=["none", "too-many", "twice"],
)
def test_a_batch_is_one_to_a_hundred_different_orders(staff, numbers):
    items = [{"number": n, "amount": "200.00"} for n in numbers]

    response = staff.post(BULK_PAY, {"items": items})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content


def test_only_an_order_that_was_paid_gets_an_email(
    two,
    staff,
    django_capture_on_commit_callbacks,
):
    good, bad = two
    before = Message.objects.count()

    with django_capture_on_commit_callbacks(execute=True):
        staff.post(
            BULK_PAY,
            {
                "items": [
                    {"number": good, "amount": "200.00"},
                    {"number": bad, "amount": "1.00"},
                ],
            },
        )

    new = Message.objects.order_by("pk")[before:]
    assert [m.order.number for m in new] == [good]


SHIP = f"{ORDERS}/bulk/ship"
DELIVER = f"{ORDERS}/bulk/deliver"


def test_shipping_uses_one_carrier_and_a_tracking_number_each(two, staff):
    paid, unpaid = two
    pay(staff, paid)

    response = staff.post(
        SHIP,
        {
            "carrier": "Yurtiçi",
            "items": [
                {"number": paid, "tracking_number": "A1"},
                {"number": unpaid, "tracking_number": "B2"},
            ],
        },
    )

    assert results(response) == {
        paid: ("ok", None),
        unpaid: ("failed", "illegal_transition"),
    }
    body = staff.get(f"{ORDERS}/{paid}").json()
    assert (body["status"], body["carrier"], body["tracking_number"]) == (
        "shipped",
        "Yurtiçi",
        "A1",
    )
    assert audit_actions(paid) == ["mark_paid", "ship"]
    assert audit_actions(unpaid) == []


def test_delivering_records_cash_on_delivery_as_paid(shop, staff):
    cod = place(shop[1]["M"], payment_method="cod", cod_fee_consent=True)
    waiting = place(shop[1]["M"])
    act(staff, cod, "ship", {"carrier": "Yurtiçi", "tracking_number": "A1"})

    response = staff.post(DELIVER, {"numbers": [cod, waiting]})

    assert results(response) == {
        cod: ("ok", None),
        waiting: ("failed", "illegal_transition"),
    }
    assert order_state(cod) == ("delivered", "paid")
    assert order_state(waiting) == ("new", "unpaid")


def test_each_list_row_names_its_legal_actions(transfer, staff):
    (row,) = staff.get(ORDERS).json()["items"]

    assert row["actions"] == ["mark_paid", "cancel", "edit_shipping"]


@pytest.mark.parametrize(
    ("action", "codename", "data"),
    [
        ("pay", "mark_paid", lambda n: {"items": [{"number": n, "amount": "200.00"}]}),
        (
            "ship",
            "manage_orders",
            lambda n: {
                "carrier": "Yurtiçi",
                "items": [{"number": n, "tracking_number": "A1"}],
            },
        ),
        ("deliver", "manage_orders", lambda n: {"numbers": [n]}),
    ],
)
def test_each_batch_needs_the_single_actions_permission(  # noqa: PLR0913, PLR0917
    shop,
    staff_user,
    api_for,
    action,
    codename,
    data,
):
    number = place(shop[1]["M"], payment_method="cod", cod_fee_consent=True)
    before = order_state(number)
    permission = Permission.objects.get(codename=codename)
    for group in staff_user.groups.all():
        group.permissions.remove(permission)

    response = api_for(staff_user).post(f"{ORDERS}/bulk/{action}", data(number))

    assert response.status_code == HTTPStatus.FORBIDDEN, response.content
    assert order_state(number) == before
