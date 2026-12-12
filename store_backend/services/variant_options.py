"""What a live Variant is called: its value of each Option, in its class's order.

Every screen and email that names a Variant reads this, never the Colour and size
columns (store-infra#350). An Order line reads the values saved at placement instead
(`line_options`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import TypedDict

from django.db.models import OuterRef
from django.db.models import Subquery

from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import OptionMeaning
from store_backend.catalog.models import VariantOptionValue

if TYPE_CHECKING:
    from collections.abc import Iterable

    from oscar.apps.catalogue.models import Product


class Shown(TypedDict):
    option_id: int
    value_id: int
    name: str
    value: str
    meaning: str
    hex_code: str | None


def of_variants(variants: Iterable[Product | int]) -> dict[int, list[Shown]]:
    """Each Variant's options (by Variant id), the colour ones with their swatch."""
    ids = [v if isinstance(v, int) else v.pk for v in variants]
    out: dict[int, list[Shown]] = {pk: [] for pk in ids}
    position = ClassOption.objects.filter(
        product_class=OuterRef("variant__product__parent__product_class"),
        option=OuterRef("option"),
    ).values("position")[:1]
    links = (
        VariantOptionValue.objects.filter(variant__product_id__in=ids)
        .select_related("option", "value")
        .annotate(position=Subquery(position))
        .order_by("position", "option_id")
    )
    for link in links:
        is_colour = link.option.meaning == OptionMeaning.COLOUR
        out[link.variant.product_id].append(
            {
                "option_id": link.option_id,
                "value_id": link.value_id,
                "name": link.option.name,
                "value": link.value.name,
                "meaning": link.option.meaning,
                "hex_code": (link.value.hex_code or None) if is_colour else None,
            },
        )
    return out


def of_variant(variant: Product) -> list[Shown]:
    return of_variants([variant])[variant.pk]


def colour_of(options: Iterable[Shown | dict]) -> dict:
    """The Variant's colour value, `{"name", "hex_code"}`, for the payloads that still
    carry a `colour`; empty when its class has no colour Option."""
    for option in options:
        if option["meaning"] == OptionMeaning.COLOUR:
            return {"name": option["value"], "hex_code": option["hex_code"] or ""}
    return {"name": "", "hex_code": ""}


def text(options: Iterable[Shown | dict]) -> str:
    """`Siyah, M`: the values alone, as an email or a list names a Variant."""
    return ", ".join(o["value"] for o in options)
