"""What the Product feed sends: titles, sale dates, channel, text, images, prices."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime

import pytest
from defusedxml import ElementTree

from store_backend.catalog.models import Campaign
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import VariantProfile
from store_backend.catalog.tests.test_google_feed import items
from store_backend.catalog.tests.test_google_feed import make_product
from store_backend.catalog.tests.test_media import make_file
from store_backend.services import catalog
from store_backend.services import media
from store_backend.services.google_feed import plain_text
from store_backend.staff.tests.conftest import staff_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def black():
    return catalog.create_colour("Siyah", "#000000")


def test_a_title_adds_the_colour_and_size(client, black):
    make_product("Keten Elbise", [(black, "M", 1)])
    (entry,) = items(client)
    assert entry["title"] == "Keten Elbise - Siyah, M"


def test_a_long_title_drops_whole_words_of_the_name(client, black):
    product, _ = make_product("Elbise", [(black, "M", 1)])
    # 29 words of "Keten" are 173 characters.
    product.title = " ".join(["Keten"] * 29)
    product.save(update_fields=["title"])

    (entry,) = items(client)

    # " - Siyah, M" is 11 characters, leaving 139: 23 words are 137.
    assert entry["title"] == " ".join(["Keten"] * 23) + " - Siyah, M"


def test_a_one_size_variant_names_only_its_colour(client, black):
    make_product("Atkı", [(black, "Tek Ebat", 1)], klass="Aksesuar")
    (entry,) = items(client)
    assert entry["title"] == "Atkı - Siyah"


def on_sale(product, starts_at=None, ends_at=None):
    made = Campaign.objects.create(
        name="İndirim",
        percentage=20,
        starts_at=starts_at,
        ends_at=ends_at,
    )
    made.products.set([product])


def test_a_sale_price_carries_the_campaigns_dates_in_shop_time(client, black):
    product, _ = make_product(variants=[(black, "M", 1)])
    on_sale(
        product,
        starts_at=datetime(2020, 1, 1, 6, 0, tzinfo=UTC),
        ends_at=datetime(2099, 12, 31, 20, 59, tzinfo=UTC),
    )
    (entry,) = items(client)
    assert entry["sale_price_effective_date"] == (
        "2020-01-01T09:00+0300/2099-12-31T23:59+0300"
    )


@pytest.mark.parametrize(
    "dates",
    [
        {},
        {"starts_at": datetime(2020, 1, 1, tzinfo=UTC)},
        {"ends_at": datetime(2099, 1, 1, tzinfo=UTC)},
    ],
)
def test_a_campaign_without_both_dates_sends_no_dates(client, black, dates):
    product, _ = make_product(variants=[(black, "M", 1)])
    on_sale(product, **dates)
    (entry,) = items(client)
    assert "sale_price" in entry
    assert "sale_price_effective_date" not in entry


def test_the_channel_names_the_shop(client, settings):
    settings.STOREFRONT_URL = "https://aura.example/"
    channel = ElementTree.fromstring(client.get("/feeds/google.xml").content).find(
        "channel",
    )
    assert channel.findtext("title") == "Auraa Giyim"
    assert channel.findtext("link") == "https://aura.example"
    assert channel.findtext("description") == "Auraa Giyim ürün akışı"


def described(client, black, markdown):
    make_product(variants=[(black, "M", 1)], description=markdown)
    (entry,) = items(client)
    return entry["description"]


def test_underscores_and_asterisks_that_are_text_are_kept(client, black):
    text = described(
        client,
        black,
        "**Kalıp** _rahat_, *keten*. Kod: model_no_7, ölçü 2*3, yıldız * tek.",
    )
    assert text == "Kalıp rahat, keten. Kod: model_no_7, ölçü 2*3, yıldız * tek."


def test_html_tags_and_table_marks_are_not_sent(client, black):
    text = described(
        client,
        black,
        "<p>Keten<br>elbise</p> <!-- not -->\n\n"
        "| Beden | Göğüs |\n|:------|------:|\n| S | 88 |\n\n"
        "---\n\n"
        "Yaş < 3 | uygun değil",
    )
    assert text == "Keten\nelbise\n\nBeden, Göğüs\nS, 88\n\nYaş < 3 | uygun değil"


def test_an_escaped_mark_is_sent_as_the_character(client, black):
    text = described(client, black, r"\*yeni\* sezon, kod A\_1, \<b\> etiketi")
    assert text == "*yeni* sezon, kod A_1, <b> etiketi"


def listed(api_for):
    body = api_for(staff_member("Staff")).get("/api/admin/google-feed").json()
    return {row["id"]: row for row in body["products"]}


def test_a_zero_priced_variant_is_left_out_and_flagged(client, api_for, black):
    own = catalog.create_brand("Kendi", own_brand=True)
    product, (free, _) = make_product(
        variants=[(black, "S", 1), (black, "M", 1)],
        brand=own,
    )
    VariantProfile.objects.filter(product=free).update(price_override="0.00")

    assert [e["size"] for e in items(client)] == ["M"]
    row = listed(api_for)[product.pk]
    assert row["left_out"] is False
    assert row["flags"] == [
        {"code": "zero_price", "skus": [free.variant_profile.sku]},
    ]


def test_a_product_with_only_zero_prices_is_left_out(client, api_for, black):
    own = catalog.create_brand("Kendi", own_brand=True)
    product, _ = make_product(
        variants=[(black, "M", 1)],
        brand=own,
        shelf_price="0.00",
    )

    assert items(client) == []
    row = listed(api_for)[product.pk]
    assert row["left_out"] is True
    assert row["reasons"] == ["zero_price"]
    assert row["flags"] == []


def test_the_image_sent_is_what_the_small_image_flag_judges(api_for, black):
    own = catalog.create_brand("Kendi", own_brand=True)
    wide, _ = make_product("Geniş", [(black, "M", 1)], brand=own, photo=False)
    tall, _ = make_product("Uzun", [(black, "M", 1)], brand=own, photo=False)
    actor = staff_member("Staff")
    # 2400x600 is sent as 1600x400; 600x1000 is sent whole.
    for product, size in ((wide, (2400, 600)), (tall, (600, 1000))):
        photo = media.upload(actor, product, make_file(size=size))
        media.process(photo.pk)

    rows = listed(api_for)

    assert rows[wide.pk]["flags"] == [{"code": "small_image", "skus": []}]
    assert tall.pk not in rows


def test_a_line_with_a_pipe_above_a_list_is_not_a_table(client, black):
    written = "Kumaş: pamuk | Yıkama: 30°\n- Ütülenebilir\n- Kurutma yok"
    assert described(client, black, written) == written


@pytest.mark.parametrize(
    ("markdown", "text"),
    [
        # A `*` with a word before it and punctuation after it opens nothing.
        ("Not*: yıkamayın. Detay*: ütülemeyin", "Not*: yıkamayın. Detay*: ütülemeyin"),
        ("Beden*, renk*: seçin", "Beden*, renk*: seçin"),
        ("*Yumuşak* ve *(ince)* keten", "Yumuşak ve (ince) keten"),
        ("*Not:* soğuk yıkayın", "Not: soğuk yıkayın"),
    ],
)
def test_only_a_pair_of_asterisks_around_text_is_formatting(markdown, text):
    assert plain_text(markdown) == text


def test_colour_and_size_are_the_names_of_the_options_values(client, black):
    make_product("Keten Elbise", [(black, "M", 1)])
    OptionValue.objects.filter(name="Siyah").update(name="Gece")
    OptionValue.objects.filter(name="M").update(name="Orta")
    (entry,) = items(client)
    assert entry["color"] == "Gece"
    assert entry["size"] == "Orta"
    assert entry["title"] == "Keten Elbise - Gece, Orta"


def test_feed_ids_and_groups_follow_the_variants_not_the_options(client, black):
    product, _ = make_product("Keten Elbise", [(black, "M", 1)])
    (before,) = items(client)
    OptionValue.objects.filter(name="M").update(name="Orta")
    (after,) = items(client)
    assert after["id"] == before["id"]
    assert after["item_group_id"] == before["item_group_id"] == f"p{product.pk}"
