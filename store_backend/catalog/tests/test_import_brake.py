"""The safety brake of a re-import: when a file must change nothing (fixed in code)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from store_backend.services import import_brake
from store_backend.services.import_brake import PriceChange


def check(known=10, in_file=10, missing=0, changes=()):
    return import_brake.check(
        known=known,
        in_file=in_file,
        missing=missing,
        price_changes=list(changes),
    )


def change(code="P1", old="100", new="100", kind="selling"):
    return PriceChange(code=code, kind=kind, old=Decimal(old), new=Decimal(new))


def test_an_ordinary_file_does_not_trip_the_brake():
    result = check(known=10, in_file=9, missing=1, changes=[change(new="120")])
    assert result.tripped is False
    assert result.reasons == []


def test_a_file_with_no_known_items_and_no_changes_is_fine():
    assert check(known=0, in_file=5).tripped is False


# --- an empty file ----------------------------------------------------------------


def test_an_empty_file_stops_a_re_import():
    result = check(known=10, in_file=0, missing=10)
    assert result.tripped is True
    assert any("boş" in reason for reason in result.reasons)


def test_an_empty_file_is_not_a_re_import_when_nothing_was_imported_before():
    assert check(known=0, in_file=0, missing=0).tripped is False


# --- too many known items missing ---------------------------------------------------


@pytest.mark.parametrize(
    ("known", "missing", "tripped"),
    [
        (10, 3, False),  # exactly 30% is allowed
        (10, 4, True),
        (100, 30, False),
        (100, 31, True),
        (3, 1, True),  # 33%
        (1, 1, True),
        (1, 0, False),
        (7, 2, False),  # 28.6%
        (7, 3, True),  # 42.9%
    ],
)
def test_more_than_thirty_percent_of_known_items_missing_stops_the_import(
    known,
    missing,
    tripped,
):
    result = check(known=known, in_file=known - missing + 1, missing=missing)
    assert result.tripped is tripped
    if tripped:
        assert any("%30" in reason for reason in result.reasons)


def test_nothing_is_missing_when_nothing_was_known():
    assert check(known=0, in_file=4, missing=0).tripped is False


# --- a price falling by more than half -------------------------------------------


@pytest.mark.parametrize(
    ("old", "new", "tripped"),
    [
        ("100", "50", False),  # exactly half is allowed
        ("100", "50.01", False),
        ("100", "49.99", True),
        ("100", "1", True),
        ("100", "0", True),
        ("100", "100", False),
        ("100", "250", False),  # rises are not the brake's business
        ("0", "0", False),  # no earlier price to fall from
        ("0", "10", False),
        ("199.90", "99.95", False),
        ("199.90", "99.94", True),
    ],
)
def test_a_price_that_would_fall_by_more_than_half_stops_the_import(old, new, tripped):
    result = check(changes=[change(old=old, new=new)])
    assert result.tripped is tripped


def test_cost_prices_are_watched_like_selling_prices():
    assert check(changes=[change(kind="cost", old="80", new="20")]).tripped is True


def test_the_reason_names_the_items_and_their_prices_and_shows_only_a_few():
    changes = [change(code=f"P{i}", old="100", new="10") for i in range(1, 8)]
    reason = next(r for r in check(changes=changes).reasons if "P1" in r)
    assert "100" in reason
    assert "10" in reason
    assert "P3" in reason
    assert "P4" not in reason  # three examples are enough
    assert "7" in reason  # but the count is shown


def test_every_reason_that_applies_is_reported():
    result = check(
        known=10,
        in_file=0,
        missing=10,
        changes=[change(old="100", new="1")],
    )
    assert len(result.reasons) == 3  # noqa: PLR2004
