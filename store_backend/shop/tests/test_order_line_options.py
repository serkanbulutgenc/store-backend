"""A past Order reads the option names and values it was placed with."""

import pytest
from oscar.apps.catalogue.models import ProductClass
from oscar.apps.order.models import Order

from store_backend.catalog.models import Colour
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.catalog.models import VariantOptionValue
from store_backend.catalog.models import VariantProfile
from store_backend.messaging.models import Message
from store_backend.services import catalog
from store_backend.services import outbox
from store_backend.shop.tests.conftest import Guest
from store_backend.shop.tests.test_reports_returns import RETURNS
from store_backend.shop.tests.test_reports_returns import by_size
from store_backend.shop.tests.test_returns import LINK
from store_backend.shop.tests.test_returns import deliver
from store_backend.shop.tests.test_returns import place
from store_backend.shop.tests.test_returns import request_return

pytestmark = pytest.mark.django_db

ORDERS = "/api/admin/orders"


@pytest.fixture
def placed(shop):
    """Two of Elbise, Siyah, M."""
    return place(shop[1]["M"])


@pytest.fixture
def staff(staff_user, api_for):
    return api_for(staff_user)


@pytest.fixture
def boss(owner, api_for):
    return api_for(owner, enrol=True)


def rename_and_resize(variant):
    """Change what the live Variant says, after the Order was placed."""
    catalog.update_colour(Colour.objects.get(name="Siyah"), name="Gece")
    # A Variant's size cannot be edited through the app.
    VariantProfile.objects.filter(product=variant).update(size="XXL")


def colour_and_size(rows):
    return [(row["colour"], row["size"]) for row in rows]


def test_tracking_shows_the_colour_and_size_that_were_ordered(shop, placed):
    rename_and_resize(shop[1]["M"])

    body = Guest().get(f"{LINK}/{placed['tracking_token']}").json()

    assert colour_and_size(body["lines"]) == [("Siyah", "M")]


def test_the_dashboard_order_shows_what_was_ordered(shop, placed, staff):
    rename_and_resize(shop[1]["M"])

    body = staff.get(f"{ORDERS}/{placed['number']}").json()

    assert colour_and_size(body["lines"]) == [("Siyah", "M")]


def test_the_invoice_sheet_describes_what_was_ordered(shop, placed, staff):
    rename_and_resize(shop[1]["M"])

    sheet = staff.get(f"{ORDERS}/{placed['number']}/invoice-sheet").json()

    assert sheet["lines"][0]["description"] == "Elbise Siyah M"


def test_return_emails_name_what_was_ordered(shop, placed, staff, owner):
    deliver(staff, placed["number"])
    rename_and_resize(shop[1]["M"])

    request_return(placed)

    for template in ("return_requested", "staff_return_request"):
        mail = Message.objects.filter(template=template).first()
        assert "Elbise (Siyah, M) x 1" in mail.body_text, template


def test_the_order_confirmation_reads_the_saved_options(shop, placed):
    rename_and_resize(shop[1]["M"])
    Message.objects.all().delete()

    outbox.notify_shopper(Order.objects.get(number=placed["number"]), "order_placed")

    assert "Elbise (Siyah, M) x 2" in Message.objects.get().body_text


def test_the_size_report_groups_by_the_size_that_was_ordered(
    shop,
    placed,
    staff,
    boss,
):
    deliver(staff, placed["number"])
    rename_and_resize(shop[1]["M"])

    assert [row[:2] for row in by_size(boss.get(RETURNS))] == [("M", 2)]
    assert "size,M," in boss.get(f"{RETURNS}.csv").content.decode("utf-8-sig")


def sold_as(class_name, size):
    """A published Product of this class with one Siyah Variant in `size`."""
    product = catalog.create_product(
        title=f"{class_name} urunu",
        product_class=ProductClass.objects.get(name=class_name),
        category=catalog.create_category(class_name + " reyonu"),
        shelf_price="100.00",
    )
    variant = catalog.create_variant(
        product,
        colour=Colour.objects.get(name="Siyah"),
        size=size,
        stock=5,
    )
    ProductProfile.objects.filter(product=product).update(
        status=ProductStatus.PUBLISHED,
    )
    return variant


def saved(placed):
    order = Order.objects.get(number=placed["number"])
    return [(o.name, o.value, o.meaning) for o in order.lines.get().saved_options.all()]


@pytest.mark.parametrize(
    ("class_name", "size", "option"),
    [
        ("Giyim", "S", "Beden"),
        ("Ayakkabı", "38", "Numara"),
        ("Sütyen", "75B", "Sütyen bedeni"),
    ],
)
def test_an_order_line_saves_its_options(shop, class_name, size, option):
    placed = place(sold_as(class_name, size))

    assert saved(placed) == [("Renk", "Siyah", "colour"), (option, size, "size")]


def test_a_one_size_line_saves_no_size(shop):
    """A one-size class has no size Option, so its lines have none to save."""
    placed = place(sold_as("Aksesuar", "Tek Ebat"))

    assert saved(placed) == [("Renk", "Siyah", "colour")]


def test_a_line_with_nothing_saved_reads_the_live_variant(shop, placed, staff, boss):
    """Only possible for an Order placed while rolled back to an older release."""
    deliver(staff, placed["number"])
    Order.objects.get(number=placed["number"]).lines.get().saved_options.all().delete()
    rename_and_resize(shop[1]["M"])
    xxl = OptionValue.objects.get(option__name="Beden", name="XXL")
    VariantOptionValue.objects.filter(
        variant__product=shop[1]["M"],
        option__name="Beden",
    ).update(value=xxl)

    body = Guest().get(f"{LINK}/{placed['tracking_token']}").json()

    assert colour_and_size(body["lines"]) == [("Gece", "XXL")]
    assert [row[:2] for row in by_size(boss.get(RETURNS))] == [("XXL", 2)]
