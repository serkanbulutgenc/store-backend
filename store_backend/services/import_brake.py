"""The safety brake of a re-import: a file that looks broken must change nothing.

A re-import (uploaded or fetched) applies nothing, and says why, when the file is empty,
when more than 30% of the items the source brought in before are missing from it,
or when any price it would write falls by more than half. The limits are fixed here
on purpose: there is no setting that can switch them off.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from decimal import Decimal

MAX_MISSING_PERCENT = 30
MAX_FALL_PERCENT = 50
EXAMPLES = 3  # price falls named in the reason


@dataclass(frozen=True)
class PriceChange:
    """A price the re-import would write: `kind` is "selling" or "cost"."""

    code: str
    kind: str
    old: Decimal
    new: Decimal

    @property
    def falls_too_far(self) -> bool:
        """New is less than half of old (exactly half is allowed).

        With no earlier price (zero) nothing can fall, and the formula says so.
        """
        return (self.old - self.new) * 100 > self.old * MAX_FALL_PERCENT


@dataclass(frozen=True)
class Brake:
    reasons: list[str] = field(default_factory=list)

    @property
    def tripped(self) -> bool:
        return bool(self.reasons)


_KIND = {"selling": "satış fiyatı", "cost": "maliyet fiyatı"}


def check(
    *,
    known: int,
    in_file: int,
    missing: int,
    price_changes: list[PriceChange],
) -> Brake:
    """`known` items were imported before, `in_file` are in this file, `missing` of the
    known ones are not in it; `price_changes` are the prices this run would write."""
    reasons: list[str] = []
    if known > 0 and in_file == 0:
        reasons.append("Dosya boş: hiç ürün içermiyor.")
    if missing * 100 > known * MAX_MISSING_PERCENT:
        reasons.append(
            f"Daha önce alınan {known} üründen {missing} tanesi dosyada yok "
            f"(%{MAX_MISSING_PERCENT} sınırı aşıldı).",
        )
    falls = [c for c in price_changes if c.falls_too_far]
    if falls:
        shown = ", ".join(
            f"{c.code}: {_KIND[c.kind]} {c.old} → {c.new}" for c in falls[:EXAMPLES]
        )
        more = f" ve {len(falls) - EXAMPLES} tane daha" if len(falls) > EXAMPLES else ""
        reasons.append(
            f"{len(falls)} fiyat yarıdan fazla düşecek "
            f"(%{MAX_FALL_PERCENT} sınırı): {shown}{more}.",
        )
    return Brake(reasons)
