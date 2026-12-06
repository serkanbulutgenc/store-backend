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
