"""Is a barcode a valid GTIN: GTIN-8, 12, 13 or 14, with a correct check digit."""

from __future__ import annotations

import pytest

from store_backend.services.gtin import google_accepts
from store_backend.services.gtin import is_valid_gtin

# Published codes of each length.
VALID = ["96385074", "036000291452", "4006381333931", "10012345678902"]


@pytest.mark.parametrize("code", VALID)
def test_a_published_code_of_each_length_is_valid(code):
    assert is_valid_gtin(code)


@pytest.mark.parametrize("code", VALID)
def test_a_wrong_check_digit_is_invalid(code):
    wrong = code[:-1] + str((int(code[-1]) + 1) % 10)
    assert not is_valid_gtin(wrong)


@pytest.mark.parametrize(
    "code",
    [
        "",
        "123",  # unsupported length
        "400638133393",  # 12 digits, but not a UPC check digit
        "40063813339311",  # 14 digits, wrong
        "010012345678902",  # 15 digits: a GTIN-14 with a leading zero
        "4006381333931 ",  # trailing space: not cleaned up
        "4006-3813-33931",  # separators: not cleaned up
        "400638133393A",
        "٤٠٠٦٣٨١٣٣٣٩٣١",  # non-ASCII digits
    ],
)
def test_other_text_is_invalid(code):
    assert not is_valid_gtin(code)


def test_google_takes_a_gtin_8():
    assert google_accepts("96385074")


@pytest.mark.parametrize(
    "code",
    [
        "20123451",  # GTIN-8 for use inside a shop
        "01234565",  # GTIN-8 for use inside a shop
        "0512345678900",  # coupon, prefix 05
        "512345678900",  # the same as a UPC: its number system is 5
    ],
)
def test_google_refuses_in_shop_and_coupon_codes(code):
    assert is_valid_gtin(code)
    assert not google_accepts(code)
