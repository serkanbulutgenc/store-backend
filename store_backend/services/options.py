"""Keep the Option tables in step with Colours, sizes, Variants and Photos.

Until the old Colour and size columns go (store-infra#347), every write to one of them
is mirrored here, creating the Options an installation does not have yet. A new
installation has none: the first Colour makes Renk, and a class's first Variant (or a
class saved while the store has Options) makes its size Option.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.db.models import Max
from django.db.models.functions import Lower

from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Colour
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionMeaning
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import ProductClassProfile
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import VariantOptionValue
from store_backend.catalog.models import VariantProfile
from store_backend.catalog.sizes import SIZES
from store_backend.catalog.sizes import SizeScheme

if TYPE_CHECKING:
    from oscar.apps.catalogue.models import ProductClass

COLOUR_OPTION = "Renk"
# Size scheme -> Option name. The numeric and one-size schemes have no Option.
SIZE_OPTIONS = {
    SizeScheme.LETTERS: "Beden",
    SizeScheme.SHOES: "Numara",
    SizeScheme.BRA: "Sütyen bedeni",
}


def _option(name: str, meaning: str) -> tuple[Option, bool]:
    found = Option.objects.annotate(low=Lower("name")).filter(low=name.lower()).first()
    if found is not None:
        return found, False
    return Option.objects.create(name=name, meaning=meaning), True


def colour_option() -> Option:
    return _option(COLOUR_OPTION, OptionMeaning.COLOUR)[0]


def _next_position(option: Option) -> int:
    top = option.values.aggregate(top=Max("sort_order"))["top"]
    return 0 if top is None else top + 1


def colour_value(colour: Colour) -> OptionValue:
    """The Renk value of a Colour, matched by its SKU code (fixed once created)."""
    option = colour_option()
    value = option.values.filter(code=colour.code).first()
    if value is None:
        value = OptionValue(
            option=option,
            code=colour.code,
            sort_order=_next_position(option),
        )
    value.name = colour.name
    value.hex_code = colour.hex_code
    value.is_active = colour.is_active
    value.save()
    return value


def size_option(scheme: str) -> Option | None:
    name = SIZE_OPTIONS.get(scheme)
    if name is None:
        return None
    option, created = _option(name, OptionMeaning.SIZE)
    if created:
        OptionValue.objects.bulk_create(
            OptionValue(option=option, name=size, code=size, sort_order=position)
            for position, size in enumerate(SIZES[scheme])
        )
    return option


def size_value(option: Option, size: str) -> OptionValue:
    value = option.values.filter(name__iexact=size).first()
    if value is None:  # outside the scheme's list, e.g. an import: keep it anyway
        value = OptionValue.objects.create(
            option=option,
            name=size,
            code=size[:16],
            sort_order=_next_position(option),
        )
    return value


def sync_class(product_class: ProductClass, *, size: bool = True) -> None:
    """Renk first, then the class's size Option if its scheme has one."""
    profile = ProductClassProfile.objects.filter(product_class=product_class).first()
    if profile is not None and profile.options_managed:
        return  # the Owner picked this class's Options (store-infra#353)
    picks = ClassOption.objects.filter(product_class=product_class)
    renk = colour_option()
    if not picks.filter(option=renk).exists():
        ClassOption.objects.create(
            product_class=product_class,
            option=renk,
            position=0,
            changes_photos=not picks.filter(changes_photos=True).exists(),
        )
    if profile is None or not size:
        return
    wanted = size_option(profile.size_scheme)
    picks.filter(option__meaning=OptionMeaning.SIZE).exclude(option=wanted).delete()
    if wanted is not None and not picks.filter(option=wanted).exists():
        ClassOption.objects.create(
            product_class=product_class,
            option=wanted,
            position=1,
        )


def sync_colour(colour: Colour) -> None:
    from oscar.apps.catalogue.models import ProductClass  # noqa: PLC0415

    colour_value(colour)
    for product_class in ProductClass.objects.all():
        sync_class(product_class, size=False)


def drop_colour(colour: Colour) -> None:
    from store_backend.services import import_sources  # noqa: PLC0415

    values = OptionValue.objects.filter(
        option__name__iexact=COLOUR_OPTION,
        code=colour.code,
    )
    for value_id in values.values_list("pk", flat=True):
        import_sources.forget_value(value_id)
    values.delete()


def sync_variant(variant: VariantProfile) -> None:
    product_class = variant.parent.product_class
    sync_class(product_class)
    colour = Colour.objects.get(pk=variant.colour_id)
    values = {colour_option().pk: colour_value(colour)}
    for pick in ClassOption.objects.filter(product_class=product_class).select_related(
        "option",
    ):
        if pick.option.meaning == OptionMeaning.SIZE:
            values[pick.option_id] = size_value(pick.option, variant.size)
    managed = ProductClassProfile.objects.filter(
        product_class=product_class,
        options_managed=True,
    ).exists()
    if managed:  # only the Options the Owner picked; an import's others are dropped
        picked = set(
            ClassOption.objects.filter(product_class=product_class).values_list(
                "option_id",
                flat=True,
            ),
        )
        values = {k: v for k, v in values.items() if k in picked}
    for option_id, value in values.items():
        VariantOptionValue.objects.update_or_create(
            variant=variant,
            option_id=option_id,
            defaults={"value": value},
        )
    VariantOptionValue.objects.filter(variant=variant).exclude(
        option_id__in=values,
    ).delete()


def sync_photo(photo: ProductPhoto) -> None:
    """A Photo tagged only with an old Colour (an import) gets the matching value. One
    tagged with an Option value is the source: its colour, if any, was derived."""
    if photo.option_value_id is not None or not photo.colour_id:
        return
    value = colour_value(photo.colour)
    ProductPhoto.objects.filter(pk=photo.pk).update(option_value=value)
    photo.option_value = value


def legacy_colour(value: OptionValue | None) -> Colour | None:
    """The old Colour a colour-Option value stands for, for the column that remains."""
    if value is None or value.option.meaning != OptionMeaning.COLOUR:
        return None
    return Colour.objects.filter(code=value.code).first()


def photo_option(product_class: ProductClass) -> Option | None:
    """The Option whose values tell a class's Photos apart, if it has one."""
    pick = (
        ClassOption.objects.filter(product_class=product_class, changes_photos=True)
        .select_related("option")
        .first()
    )
    return pick.option if pick else None
