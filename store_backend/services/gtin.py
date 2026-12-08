"""GTIN check: the barcode digits that Google and the marketplaces read.

A barcode is only judged here, never changed: a code with a space, a hyphen or a wrong
digit is simply not a valid GTIN, and the Owner may still keep it (in-shop codes).
"""

from __future__ import annotations

GTIN_LENGTHS = (8, 12, 13, 14)


def is_valid_gtin(code: str) -> bool:
    """Digits only, GTIN-8, 12, 13 or 14, with a correct GS1 check digit."""
    if len(code) not in GTIN_LENGTHS or not (code.isascii() and code.isdigit()):
        return False
    *body, check = (int(c) for c in code)
    # From the right, the digits before the check digit weigh 3, 1, 3, 1, ...
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


# Prefixes Google rejects (in-store, coupon and restricted-distribution codes), read
# on the code as an EAN-13: a UPC-12 gets a leading 0, a GTIN-14 loses its indicator.
GOOGLE_REFUSED_PREFIXES = ("02", "04", "05", "2", "98", "99")
# A GTIN-8 has its own numbering: these first digits are for use inside a shop.
IN_SHOP_GTIN8 = ("0", "2")


def google_value(code: str | None) -> str | None:
    """The barcode as the feed and the page's structured data send it, or None."""
    return code if code and google_accepts(code) else None


def google_accepts(code: str) -> bool:
    """A valid GTIN that is not an in-shop or coupon code. The rest is kept in the
    shop but not sent."""
    if not is_valid_gtin(code):
        return False
    if len(code) == 8:  # noqa: PLR2004
        return not code.startswith(IN_SHOP_GTIN8)
    ean13 = code.zfill(13) if len(code) < 13 else code[-13:]  # noqa: PLR2004
    return not ean13.startswith(GOOGLE_REFUSED_PREFIXES)
