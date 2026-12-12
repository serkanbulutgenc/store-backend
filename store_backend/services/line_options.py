"""The option names and values an Order line was sold with.

Saved at placement, so renaming a Colour never changes a past Order. Every view of a
past Order reads them from here; load `saved_options` along with the lines.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.db.models import Case
from django.db.models import CharField
from django.db.models import Exists
from django.db.models import OuterRef
from django.db.models import Subquery
from django.db.models import Value
from django.db.models import When
from django.db.models.functions import Coalesce

from store_backend.catalog.models import OptionMeaning
from store_backend.services import variant_options
from store_backend.shop.models import OrderLineOption

if TYPE_CHECKING:
    from oscar.apps.catalogue.models import Product
    from oscar.apps.order.models import Line

Meaning = OrderLineOption.Meaning

# What a screen or report can find by meaning; any other Option is saved without one.
_SAVED_MEANINGS = {
    OptionMeaning.COLOUR: Meaning.COLOUR,
    OptionMeaning.SIZE: Meaning.SIZE,
}


def of_variant(variant: Product) -> list[tuple[str, str, str]]:
    """The (name, value, meaning) of each Option of a live Variant, in its class's
    order."""
    return [
        (option["name"], option["value"], _SAVED_MEANINGS.get(option["meaning"], ""))
        for option in variant_options.of_variant(variant)
    ]


def save(line: Line, variant: Product) -> None:
    OrderLineOption.objects.bulk_create(
        OrderLineOption(
            line=line,
            position=position,
            name=name,
            value=value,
            meaning=meaning,
        )
        for position, (name, value, meaning) in enumerate(of_variant(variant))
    )


def colour_and_size(line: Line) -> dict[str, str]:
    """The line's colour and size as ordered, empty where it had none."""
    options = [(o.name, o.value, o.meaning) for o in line.saved_options.all()]
    if not options:
        # Placed by a release that saved nothing (only possible after a rollback).
        options = of_variant(line.product)
    found = {meaning: value for _name, value, meaning in options}
    return {
        "colour": found.get(Meaning.COLOUR, ""),
        "size": found.get(Meaning.SIZE, ""),
    }


def describe(line: Line) -> dict:
    """What a view of an Order line shows: its colour and size, and every option as
    ordered (`options`, and their values as one text)."""
    options = [(o.name, o.value, o.meaning) for o in line.saved_options.all()]
    if not options:
        # Placed by a release that saved nothing (only possible after a rollback).
        options = of_variant(line.product)
    return {
        **colour_and_size(line),
        "options": [{"name": name, "value": value} for name, value, _ in options],
        "options_text": ", ".join(value for _, value, _ in options),
    }


def size_expression(prefix: str) -> Case:
    """`colour_and_size(line)["size"]` as SQL, for grouping a report by it. `prefix`
    leads from the queried model to its Order line."""
    saved = OrderLineOption.objects.filter(line=OuterRef(f"{prefix}pk"))
    size = saved.filter(meaning=Meaning.SIZE).values("value")[:1]
    live = f"{prefix}product__variant_profile__size"
    return Case(
        When(Exists(saved), then=Coalesce(Subquery(size), Value(""))),
        default=Coalesce(live, Value("")),
        output_field=CharField(),
    )
