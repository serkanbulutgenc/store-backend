"""Comparing a newer file with what a source imported before (no database, no writes).

`compare` takes what the file says about one known item (`Wanted`) and what the shop
has now (`Known`) and lists the differences the source may overwrite. A field the source
may not overwrite never shows as a change; "their stock" never shows one either; and a
value the file leaves blank never clears what the shop has.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

LABELS = {
    "cost_price": "Maliyet fiyatı",
    "price": "Satış fiyatı",
    "stock": "Stok",
    "title": "Ürün adı",
    "description": "Açıklama",
    "brand": "Marka",
    "gender": "Cinsiyet",
    "age_group": "Yaş grubu",
}
PRICE_FIELDS = ("cost_price", "price")


@dataclass
class PlannedChange:
    field: str
    label: str
    old: str | None
    new: str | None
    variant: str | None = None  # the file's variant code, for a variant's stock


@dataclass
class KnownVariant:
    stock: int | None  # on hand now


@dataclass
class Known:
    """What the shop has for an item this source imported before."""

    product_id: int
    title: str
    cost_price: str | None
    price: str
    description: str
    brand: str | None
    gender: str
    age_group: str
    variants: dict[str, KnownVariant] = field(default_factory=dict)  # by source code


@dataclass
class Wanted:
    """What the newer file says about the item; None or "" means it says nothing."""

    cost_price: str | None
    price: str | None
    title: str
    description: str | None
    brand: str
    gender: str
    age_group: str
    stock: dict[str, int | None] = field(default_factory=dict)  # by variant code


@dataclass
class Comparison:
    changes: list[PlannedChange]
    new_variants: list[str]
    missing_variants: list[str]


def _differs(old: str | None, new: str | None) -> bool:
    return new is not None and new not in ("", old or "")


def compare(
    *,
    overwrite: Iterable[str],
    stock_mode: str,
    known: Known,
    wanted: Wanted,
) -> Comparison:
    allowed = set(overwrite)
    changes: list[PlannedChange] = []

    def add(name: str, old: str | None, new: str | None, variant: str | None = None):
        if name in allowed and _differs(old, new):
            changes.append(PlannedChange(name, LABELS[name], old, new, variant))

    add("cost_price", known.cost_price, wanted.cost_price)
    add("price", known.price, wanted.price)
    add("title", known.title, wanted.title)
    add("description", known.description, wanted.description)
    if wanted.brand and (known.brand or "").casefold() != wanted.brand.casefold():
        add("brand", known.brand, wanted.brand)
    add("gender", known.gender, wanted.gender)
    add("age_group", known.age_group, wanted.age_group)
    if stock_mode == "mine":
        for code, stock in wanted.stock.items():
            current = known.variants.get(code)
            if current is not None and stock is not None and current.stock != stock:
                add(
                    "stock",
                    None if current.stock is None else str(current.stock),
                    str(stock),
                    code,
                )
    in_file = set(wanted.stock)
    return Comparison(
        changes,
        [code for code in wanted.stock if code not in known.variants],
        [code for code in known.variants if code not in in_file],
    )
