"""Storefront product listing: filters, sorting, product cards and facet counts.

Filters come in two kinds. Product filters (category, text, brand, price) apply to the
Product. Variant filters (Option values, the old colour and size, in stock) must all be
met by *one* Variant of the Product, so "black" and "M" means a black Variant in size M;
chosen values of one Option widen the choice, values of different Options narrow it.
Facet counts for a dimension respect every other active filter but not that
dimension's own, so Shoppers can see what widening a choice would add.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING
from typing import Any

from django.core.cache import cache
from django.db.models import Avg
from django.db.models import Case
from django.db.models import Count
from django.db.models import Exists
from django.db.models import F
from django.db.models import IntegerField
from django.db.models import Max
from django.db.models import Min
from django.db.models import OuterRef
from django.db.models import Subquery
from django.db.models import Sum
from django.db.models import When
from django.db.models.functions import Coalesce
from django.db.models.functions import Collate
from oscar.apps.catalogue.models import Category
from oscar.apps.catalogue.models import ProductCategory
from oscar.apps.order.models import Line

from store_backend.api.errors import NotFoundError
from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import Attribute
from store_backend.catalog.models import AttributeOption
from store_backend.catalog.models import AttributeValue
from store_backend.catalog.models import Brand
from store_backend.catalog.models import CategoryProfile
from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Colour
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionMeaning
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.models import ProductStatus
from store_backend.catalog.models import SlugRedirect
from store_backend.catalog.models import VariantOptionValue
from store_backend.catalog.models import VariantProfile
from store_backend.catalog.sizes import SIZES
from store_backend.services import attributes
from store_backend.services import campaign_pricing
from store_backend.services import catalog
from store_backend.services import categories
from store_backend.services import gtin
from store_backend.services import reviews
from store_backend.services import search
from store_backend.services import size_guides
from store_backend.services import stock
from store_backend.services.order_ops import STATUS_CANCELLED
from store_backend.services.order_ops import STATUS_RETURNED
from store_backend.shop.models import Review
from store_backend.shop.models import ReviewStatus

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from django.db.models import QuerySet

PAGE_SIZE = 24
_SIZE_ORDER = {
    size: i
    for i, size in enumerate(dict.fromkeys(s for v in SIZES.values() for s in v))
}


@dataclass(frozen=True)
class Filters:
    category: str | None = None
    q: str = ""
    colours: list[int] = field(default_factory=list)
    sizes: list[str] = field(default_factory=list)
    brands: list[int] = field(default_factory=list)
    price_min: Decimal | None = None
    price_max: Decimal | None = None
    in_stock: bool = True
    on_sale: bool = False
    options: list[int] = field(default_factory=list)
    # Selected option ids grouped by attribute; filled in by `resolve`.
    groups: dict[int, list[int]] = field(default_factory=dict)
    # Chosen Option values (ids), and the same by Option; filled in by `resolve`.
    option_values: list[int] = field(default_factory=list)
    value_groups: dict[int, list[int]] = field(default_factory=dict)
    # The winning Campaign percentage per Product, resolved once per request by
    # `resolve` so that the many pools of one listing do not each look the rules up.
    campaign_pct: Any = None
    # Count only Orders placed since then when sorting by `popular` (the homepage
    # Best-selling window); None counts them all.
    sold_since: datetime | None = None
    # The Products Elasticsearch matches for `q`, asked once per request by `resolve`.
    matches: list[int] | None = None


def resolve(f: Filters) -> Filters:
    """Group the chosen option ids by attribute: any of one attribute's options, and
    every attribute that has a choice. Unknown option ids are ignored. Also resolves
    the Campaigns in force and the Elasticsearch matches, once."""
    if f.matches is None and f.q.strip():
        f = replace(f, matches=search.engine_matches(f.q))
    if f.campaign_pct is None:
        f = replace(f, campaign_pct=campaign_pricing.percentage_sql())
    if f.option_values and not f.value_groups:
        value_groups: dict[int, list[int]] = {}
        for option_id, value_id in OptionValue.objects.filter(
            pk__in=f.option_values,
        ).values_list("option_id", "pk"):
            value_groups.setdefault(option_id, []).append(value_id)
        f = replace(f, value_groups=value_groups)
    if not f.options or f.groups:
        return f
    groups: dict[int, list[int]] = {}
    pairs = AttributeOption.objects.filter(pk__in=f.options).values_list(
        "attribute_id",
        "pk",
    )
    for attribute_id, option_id in pairs:
        groups.setdefault(attribute_id, []).append(option_id)
    return replace(f, groups=groups)


# --- query building ------------------------------------------------------------


def _variants(
    *,
    colours: list[int] | None = None,
    sizes: list[str] | None = None,
    value_groups: dict[int, list[int]] | None = None,
    in_stock: bool = False,
) -> QuerySet[VariantProfile]:
    """Variants meeting the given variant filters (a blank filter is not applied)."""
    qs = VariantProfile.objects.annotate(
        available=stock.available_sql("product__stockrecords__"),
    )
    if colours:
        qs = qs.filter(colour_id__in=colours)
    if sizes:
        qs = qs.filter(size__in=sizes)
    for value_ids in (value_groups or {}).values():
        qs = qs.filter(
            Exists(
                VariantOptionValue.objects.filter(
                    variant=OuterRef("pk"),
                    value_id__in=value_ids,
                ),
            ),
        )
    if in_stock:
        qs = qs.filter(available__gt=0)
    return qs


def _price_from() -> Subquery:
    cheapest = (
        VariantProfile.objects.filter(parent=OuterRef("product_id"))
        .values("parent")
        .annotate(
            low=Min(Coalesce("price_override", F("parent__profile__shelf_price"))),
        )
        .values("low")
    )
    return Subquery(cheapest)


def _category_ids(slug: str) -> list[int]:
    """The Category and its visible descendants; a hidden Category is not found."""
    return categories.visible_ids_under(categories.get_visible(slug))


def published(campaign_pct: Any = None) -> QuerySet[ProductProfile]:
    """Published Products with `shelf_from` (their cheapest Variant's Shelf price),
    `campaign_pct` (the winning Campaign's percentage, 0 if none) and `price_from`
    (the cheapest price after it), the one price every filter and sort goes by."""
    return (
        ProductProfile.objects.filter(status=ProductStatus.PUBLISHED)
        .annotate(
            shelf_from=_price_from(),
            campaign_pct=(
                campaign_pricing.percentage_sql()
                if campaign_pct is None
                else campaign_pct
            ),
        )
        .annotate(
            price_from=campaign_pricing.discounted_sql(
                F("shelf_from"),
                F("campaign_pct"),
            ),
        )
    )


def _pool(  # noqa: C901
    f: Filters,
    *,
    skip: str | None = None,
    skip_attribute: int | None = None,
    skip_attributes: bool = False,
) -> QuerySet[ProductProfile]:
    """Published Products meeting the Product filters, except the `skip` dimension
    (and the chosen attribute options of `skip_attribute`, or of all with
    `skip_attributes`)."""
    qs = published(f.campaign_pct)
    if f.category:
        in_category = ProductCategory.objects.filter(
            product=OuterRef("product_id"),
            category_id__in=_category_ids(f.category),
        )
        qs = qs.filter(Exists(in_category))
    if f.q.strip():
        qs = search.search(qs, f.q, f.matches)
    if f.on_sale:
        qs = qs.filter(old_price__isnull=False)
    if f.brands and skip != "brand":
        qs = qs.filter(brand_id__in=f.brands)
    if skip != "price":
        if f.price_min is not None:
            qs = qs.filter(price_from__gte=f.price_min)
        if f.price_max is not None:
            qs = qs.filter(price_from__lte=f.price_max)
    if not skip_attributes:
        for attribute_id, option_ids in f.groups.items():
            if attribute_id == skip_attribute:
                continue
            has_option = AttributeValue.objects.filter(
                product=OuterRef("product_id"),
                option_id__in=option_ids,
            )
            qs = qs.filter(Exists(has_option))
    return qs


def _with_matching_variant(
    qs: QuerySet[ProductProfile],
    f: Filters,
    *,
    colours: bool = True,
    sizes: bool = True,
) -> QuerySet[ProductProfile]:
    variants = _variants(
        colours=f.colours if colours else None,
        sizes=f.sizes if sizes else None,
        value_groups=f.value_groups,
        in_stock=f.in_stock,
    ).filter(parent=OuterRef("product_id"))
    return qs.filter(Exists(variants))


def matching(f: Filters) -> QuerySet[ProductProfile]:
    f = resolve(f)
    return _with_matching_variant(_pool(f), f)


# --- facets --------------------------------------------------------------------


def _colour_facet(f: Filters) -> list[dict]:
    pool = _pool(f).values("product_id")
    rows = (
        _variants(sizes=f.sizes, value_groups=f.value_groups, in_stock=f.in_stock)
        .filter(parent__in=pool)
        .filter(colour__isnull=False)
        .values("colour_id")
        .annotate(n=Count("parent", distinct=True))
    )
    colours = Colour.objects.in_bulk([r["colour_id"] for r in rows])
    return sorted(
        (
            {
                "id": r["colour_id"],
                "name": colours[r["colour_id"]].name,
                "hex_code": colours[r["colour_id"]].hex_code,
                "count": r["n"],
            }
            for r in rows
        ),
        key=lambda c: c["name"],
    )


def _size_facet(f: Filters) -> list[dict]:
    pool = _pool(f).values("product_id")
    rows = (
        _variants(colours=f.colours, value_groups=f.value_groups, in_stock=f.in_stock)
        .filter(parent__in=pool)
        .exclude(size="")
        .values("size")
        .annotate(n=Count("parent", distinct=True))
    )
    return sorted(
        ({"size": r["size"], "count": r["n"]} for r in rows),
        key=lambda s: (_SIZE_ORDER.get(s["size"], len(_SIZE_ORDER)), s["size"]),
    )


def _chosen_values(f: Filters, option: Option) -> set[int]:
    """The Option's values the Shopper chose, by id or by an old colour/size link."""
    chosen = {v for v in f.option_values if v in set(f.value_groups.get(option.pk, ()))}
    if option.meaning == OptionMeaning.COLOUR and f.colours:
        codes = Colour.objects.filter(pk__in=f.colours).values("code")
        chosen.update(option.values.filter(code__in=codes).values_list("pk", flat=True))
    if option.meaning == OptionMeaning.SIZE and f.sizes:
        wanted = {size.lower() for size in f.sizes}
        chosen.update(v.pk for v in option.values.all() if v.name.lower() in wanted)
    return chosen


def _option_facets(f: Filters) -> list[dict]:
    """One facet per Option the matching Products' Variants use, each value with the
    Products it would show. Like the other facets, an Option's counts ignore its own
    choice (and the old colour or size link of its kind) but respect every other
    filter."""
    pool = _pool(f).values("product_id")
    present = (
        VariantOptionValue.objects.filter(variant__parent__in=pool)
        .values_list("option_id", flat=True)
        .distinct()
    )
    facets = []
    for option in (
        Option.objects.filter(pk__in=present)
        .annotate(first_position=Min("class_options__position"))
        .order_by(F("first_position").asc(nulls_last=True), "pk")
    ):
        is_colour = option.meaning == OptionMeaning.COLOUR
        variants = _variants(
            colours=None if is_colour else f.colours,
            sizes=None if option.meaning == OptionMeaning.SIZE else f.sizes,
            value_groups={k: v for k, v in f.value_groups.items() if k != option.pk},
            in_stock=f.in_stock,
        ).filter(parent__in=pool)
        counts = dict(
            VariantOptionValue.objects.filter(option=option, variant__in=variants)
            .values_list("value_id")
            .annotate(n=Count("variant__parent", distinct=True))
            .values_list("value_id", "n"),
        )
        chosen = _chosen_values(f, option)
        values = [
            {
                "id": v.pk,
                "name": v.name,
                "hex_code": (v.hex_code or None) if is_colour else None,
                "count": counts.get(v.pk, 0),
                "selected": v.pk in chosen,
            }
            for v in option.values.filter(pk__in=counts.keys() | chosen)
        ]
        if values:
            facets.append(
                {
                    "id": option.pk,
                    "name": option.name,
                    "meaning": option.meaning,
                    "values": values,
                },
            )
    return facets


def _brand_facet(f: Filters) -> list[dict]:
    pool = _with_matching_variant(_pool(f, skip="brand"), f)
    rows = pool.filter(brand__isnull=False).values("brand_id").annotate(n=Count("pk"))
    brands = Brand.objects.in_bulk([r["brand_id"] for r in rows])
    return sorted(
        (
            {
                "id": r["brand_id"],
                "name": brands[r["brand_id"]].name,
                "count": r["n"],
                "logo_url": brands[r["brand_id"]].logo_url(),
            }
            for r in rows
        ),
        key=lambda b: b["name"],
    )


def _attribute_facets(f: Filters) -> list[dict]:
    """One facet per filterable option-list Attribute that the matching Products have.

    Like the other facets, an attribute's counts ignore its own choice but respect every
    other filter, so a Shopper sees what widening that choice would add.
    """
    everyone = _with_matching_variant(_pool(f, skip_attributes=True), f)
    present = (
        AttributeValue.objects.filter(
            product_id__in=everyone.values("product_id"),
            attribute__is_filterable=True,
            option__isnull=False,
        )
        .values_list("attribute_id", flat=True)
        .distinct()
    )
    facets = []
    for attribute in (
        Attribute.objects.filter(pk__in=present)
        .select_related("product_class")
        .prefetch_related("options")
        .order_by("product_class_id", "sort_order", "pk")
    ):
        pool = _with_matching_variant(_pool(f, skip_attribute=attribute.pk), f)
        counts = dict(
            AttributeValue.objects.filter(
                attribute=attribute,
                product_id__in=pool.values("product_id"),
            )
            .values_list("option_id")
            .annotate(n=Count("product", distinct=True))
            .values_list("option_id", "n"),
        )
        options = [
            {"id": o.pk, "label": o.label, "count": counts[o.pk]}
            for o in attribute.options.all()
            if o.pk in counts
        ]
        if options:
            facets.append(
                {
                    "id": attribute.pk,
                    "name": attribute.name,
                    "product_class": attribute.product_class.name,
                    "options": options,
                },
            )
    return facets


def _price_range(f: Filters) -> dict:
    pool = _with_matching_variant(_pool(f, skip="price"), f)
    agg = pool.aggregate(low=Min("price_from"), high=Max("price_from"))
    return {"min": agg["low"], "max": agg["high"]}


# --- cards ---------------------------------------------------------------------


def card_image(photos: list[ProductPhoto]) -> dict | None:
    ready = [p for p in photos if p.status == ProductPhoto.Status.READY]
    if not ready:
        return None
    chosen = next((p for p in ready if p.is_primary), ready[0])
    return {
        "alt": chosen.effective_alt_text,
        "sizes": sorted(chosen.derivative_urls(), key=lambda d: d["width"]),
    }


def product_card(
    profile: ProductProfile,
    variants: list,
    photos: list,
    rating: tuple[float | None, int] = (None, 0),
) -> dict:
    in_stock = [v for v in variants if v["available"] > 0]
    shown = in_stock or variants
    seen: dict[int, Colour] = {}
    for v in shown:
        if v["colour"] is not None:
            seen.setdefault(v["colour"].pk, v["colour"])
    price = (
        profile.price_from if profile.price_from is not None else profile.shelf_price
    )
    percentage = profile.campaign_pct or None
    return {
        "id": profile.product_id,
        "slug": profile.slug,
        "title": profile.product.title,
        "price": price,
        # The Shelf price to strike through while a Campaign runs on the Product, which
        # also hides the Old price.
        "shelf_price": profile.shelf_from if percentage else None,
        "campaign_percentage": percentage,
        # Only meaningful against the Product price, not a Variant's override.
        "old_price": (
            profile.old_price
            if not percentage and price == profile.shelf_price
            else None
        ),
        "sold_out": not in_stock,
        "image": card_image(photos),
        "rating_average": rating[0],
        "rating_count": rating[1],
        "colours": [
            {"id": c.pk, "name": c.name, "hex_code": c.hex_code}
            for c in sorted(seen.values(), key=lambda c: c.name)
        ],
    }


def page_colours(variants: list) -> list[dict]:
    """Every colour of a Product for its page, sold-out ones included: a Product feed
    link to a sold-out colour must open a page that names it. Cards list fewer."""
    coloured = [v for v in variants if v["colour"] is not None]
    colours = {v["colour"].pk: v["colour"] for v in coloured}
    stocked = {v["colour"].pk for v in coloured if v["available"] > 0}
    return [
        {
            "id": c.pk,
            "name": c.name,
            "hex_code": c.hex_code,
            "sold_out": c.pk not in stocked,
        }
        for c in sorted(colours.values(), key=lambda c: c.name)
    ]


def page_options(product, variants: list) -> list[dict]:
    """The class's Options in order, each with the values this Product's Variants use.
    `variants` come from `variants_by_product(with_options=True)`."""
    picks = (
        ClassOption.objects.filter(product_class_id=product.product_class_id)
        .select_related("option")
        .order_by("position")
    )
    options = []
    for pick in picks:
        used: dict[int, OptionValue] = {}
        sold_out: dict[int, bool] = {}
        for v in variants:
            value = v["option_values"].get(pick.option_id)
            if value is not None:
                used[value.pk] = value
                sold_out[value.pk] = (
                    sold_out.get(value.pk, True) and v["available"] <= 0
                )
        is_colour = pick.option.meaning == OptionMeaning.COLOUR
        options.append(
            {
                "id": pick.option_id,
                "name": pick.option.name,
                "meaning": pick.option.meaning,
                "changes_photos": pick.changes_photos,
                "values": [
                    {
                        "id": value.pk,
                        "name": value.name,
                        "hex_code": (value.hex_code or None) if is_colour else None,
                        "sold_out": sold_out[value.pk],
                    }
                    for value in sorted(
                        used.values(),
                        key=lambda value: (value.sort_order, value.pk),
                    )
                ],
            },
        )
    return options


def option_value_ids(variant: dict, options: list[dict]) -> list[int]:
    """The Variant's value of each Option, in the class's order."""
    return [
        variant["option_values"][o["id"]].pk
        for o in options
        if o["id"] in variant["option_values"]
    ]


def option_pairs(variant: dict) -> list[tuple[int, int]]:
    """(Option id, value id) pairs, for a link that opens the page on this Variant."""
    return sorted((o, value.pk) for o, value in variant["option_values"].items())


def variant_shelf(variant: dict, profile: ProductProfile) -> Decimal:
    override = variant["price_override"]
    return override if override is not None else profile.shelf_price


def variant_price(variant: dict, profile: ProductProfile) -> Decimal:
    shelf = variant_shelf(variant, profile)
    if not profile.campaign_pct:
        return shelf
    return campaign_pricing.discounted(shelf, profile.campaign_pct)


def variants_by_product(
    parent_ids: list[int],
    *,
    with_options: bool = False,
) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {pk: [] for pk in parent_ids}
    rows = (
        _variants()
        .filter(parent_id__in=parent_ids)
        .select_related("colour", "product")
        .order_by("colour__name", "pk")
    )
    for v in rows:
        out[v.parent_id].append(
            {
                "id": v.product_id,
                "colour": v.colour,
                "size": v.size,
                "sku": v.sku,
                "feed_id": v.feed_id,
                "barcode": v.barcode,
                "available": max(v.available or 0, 0),
                "price_override": v.price_override,
            },
        )
    if with_options:
        found: dict[int, dict[int, OptionValue]] = {}
        for link in VariantOptionValue.objects.filter(
            variant__parent_id__in=parent_ids,
        ).select_related("variant", "value"):
            found.setdefault(link.variant.product_id, {})[link.option_id] = link.value
        for rows in out.values():
            for v in rows:
                v["option_values"] = found.get(v["id"], {})
    return out


def photos_by_product(parent_ids: list[int]) -> dict[int, list[ProductPhoto]]:
    out: dict[int, list[ProductPhoto]] = {pk: [] for pk in parent_ids}
    for photo in ProductPhoto.objects.filter(product_id__in=parent_ids).select_related(
        "product",
        "colour",
    ):
        out[photo.product_id].append(photo)
    return out


def _units_sold(since: datetime | None = None) -> Coalesce:
    """Units sold across the Product's Variants, not counting undone Orders; only
    Orders placed since `since` when given."""
    lines = Line.objects.filter(product__parent_id=OuterRef("product_id")).exclude(
        order__status__in=(STATUS_CANCELLED, STATUS_RETURNED),
    )
    if since is not None:
        lines = lines.filter(order__date_placed__gte=since)
    sold = (
        lines.values("product__parent_id")
        .annotate(units=Sum("quantity"))
        .values("units")
    )
    return Coalesce(Subquery(sold), 0)


def public_brands() -> QuerySet[Brand]:
    """Brands the Storefront shows: at least one published Product carries them."""
    carried = ProductProfile.objects.filter(
        brand=OuterRef("pk"),
        status=ProductStatus.PUBLISHED,
    )
    return Brand.objects.filter(Exists(carried))


def brand_path(brand_id: int) -> str:
    """A Brand has no page of its own: the search results filtered to it."""
    return f"/ara?brand={brand_id}"


def has_stock() -> Exists:
    """Whether any Variant of the Product can be bought."""
    return Exists(_variants(in_stock=True).filter(parent=OuterRef("product_id")))


def _order(qs: QuerySet[ProductProfile], sort: str, f: Filters) -> QuerySet:  # noqa: PLR0911
    qs = qs.annotate(has_stock=has_stock())
    if sort == "relevance" and f.q.strip():
        return qs.order_by(
            "-has_stock",
            F("engine_position").asc(nulls_last=True),
            "-relevance",
            "-product_id",
        )
    if sort == "price_asc":
        return qs.order_by("-has_stock", "price_from", "-product_id")
    if sort == "price_desc":
        return qs.order_by("-has_stock", "-price_from", "-product_id")
    if sort == "name_asc":
        # Turkish collation, so ı/İ/ş/ğ sort where a Turkish reader expects them.
        qs = qs.annotate(title_tr=Collate("product__title", "tr-x-icu"))
        return qs.order_by("-has_stock", "title_tr", "-product_id")
    if sort == "popular":
        qs = qs.annotate(units_sold=_units_sold(f.sold_since))
        return qs.order_by("-has_stock", "-units_sold", "-product_id")
    if sort == "rating_desc":
        average = (
            Review.objects.filter(
                product_id=OuterRef("product_id"),
                status=ReviewStatus.PUBLISHED,
            )
            .values("product_id")
            .annotate(avg=Avg("stars"))
            .values("avg")
        )
        qs = qs.annotate(rating_avg=Subquery(average))
        return qs.order_by(
            "-has_stock",
            F("rating_avg").desc(nulls_last=True),
            "-product_id",
        )
    return qs.order_by("-has_stock", "-product_id")


def cards(f: Filters, *, sort: str = "newest", limit: int = PAGE_SIZE) -> list[dict]:
    """The first `limit` cards of a listing, without its count or facets."""
    f = resolve(f)
    qs = _order(matching(f).select_related("product"), sort, f)
    return cards_for(list(qs[:limit]))


def listing(f: Filters, *, sort: str = "newest", page: int = 1) -> dict:
    f = resolve(f)
    qs = _order(matching(f).select_related("product"), sort, f)
    total = qs.count()
    offset = (page - 1) * PAGE_SIZE
    profiles = list(qs[offset : offset + PAGE_SIZE])
    return {
        "items": cards_for(profiles),
        "total": total,
        "page": page,
        "page_size": PAGE_SIZE,
        "facets": {
            "colours": _colour_facet(f),
            "sizes": _size_facet(f),
            "brands": _brand_facet(f),
            "price": _price_range(f),
            "attributes": _attribute_facets(f),
            "variant_options": _option_facets(f),
        },
    }


# --- product page --------------------------------------------------------------


THUMBNAIL_WIDTH = 400


def _thumbnail_url(profile: CategoryProfile) -> str | None:
    """The menu thumbnail of a Category: its ready image at about 400 px."""
    if profile.image_status != CategoryProfile.ImageStatus.READY:
        return None
    sizes = sorted(profile.image_derivative_urls(), key=lambda s: s["width"])
    if not sizes:
        return None
    for size in sizes:
        if size["width"] >= THUMBNAIL_WIDTH:
            return size["url"]
    return sizes[-1]["url"]


def category_tree(depth: int = 2) -> list[dict]:
    """Visible Categories as a tree down to `depth` levels, each group in sibling
    order (sort order, then name), for the menu. Every node carries `child_count`, its
    visible direct children, even when they are below the cut-off, and an `image_url`
    (the smallest derivative of at least 400 px, else the largest) once its image is
    ready, else None."""
    nodes = categories.ordered(categories.visible().order_by("path"))
    child_counts: dict[str, int] = {}
    for c in nodes:
        parent_path = c.path[: -Category.steplen]
        child_counts[parent_path] = child_counts.get(parent_path, 0) + 1
    built: dict[str, dict] = {}
    roots: list[dict] = []
    for c in sorted(nodes, key=lambda c: c.depth):  # stable: sibling order kept
        if c.depth > depth:
            break
        node = {
            "name": c.name,
            "slug": c.slug,
            "child_count": child_counts.get(c.path, 0),
            "image_url": _thumbnail_url(c.profile),
            "children": [],
        }
        built[c.path] = node
        if c.depth == 1:
            roots.append(node)
        else:
            built[c.path[: -Category.steplen]]["children"].append(node)
    return roots


def home_categories() -> list[dict]:
    """The Categories the Owner picked for the homepage row, in the Owner's order (then
    by name), each with its thumbnail URL once the image is ready, else None. A hidden
    Category, or one under a hidden parent, is left out."""
    picked = categories.visible().filter(profile__show_on_home=True)
    ordered = sorted(
        picked.select_related("profile"),
        key=lambda c: (c.profile.home_order, c.name.casefold()),
    )
    return _category_cards(ordered)


def picked_categories(ids: list[int]) -> list[dict]:
    """The given Categories as homepage cards, in the order given. A hidden or deleted
    one is left out."""
    found = {c.pk: c for c in categories.visible().filter(pk__in=ids)}
    return _category_cards([found[i] for i in ids if i in found])


def _category_cards(ordered: list[Category]) -> list[dict]:
    return [
        {
            "name": c.name,
            "slug": c.slug,
            "image_url": _thumbnail_url(c.profile),
            "image_alt": c.profile.image_alt,
        }
        for c in ordered
    ]


def category_page(slug: str) -> dict:
    """What a Category page shows: copy, image, SEO fields, breadcrumb and children.
    A hidden Category (or one under a hidden parent) is not found."""
    category = categories.get_visible(slug)
    profile = category.profile
    image = categories.cover_image(category)
    children = categories.ordered(
        categories.visible().filter(
            path__startswith=category.path,
            depth=category.depth + 1,
        ),
    )
    return {
        "name": category.name,
        "slug": category.slug,
        "description": profile.description,
        "seo_title": profile.seo_title,
        "seo_description": profile.seo_description,
        "image": image,
        "breadcrumbs": [
            {"name": a.name, "slug": a.slug} for a in category.get_ancestors()
        ],
        "children": [{"name": c.name, "slug": c.slug} for c in children],
    }


def size_guide(slug: str) -> str:
    """The effective Size guide of a published Product; not found when none applies."""
    profile = (
        published()
        .select_related("product__product_class__profile")
        .filter(slug=slug)
        .first()
    )
    text = size_guides.effective_guide(profile) if profile else None
    if text is None:
        raise NotFoundError
    return text


def detail(slug: str) -> dict:
    """A published Product for its page; drafts and archived Products are not found."""
    profile = (
        published()
        .select_related("product__product_class__profile", "brand")
        .filter(slug=slug)
        .first()
    )
    if profile is None:
        # An old slug answers with the Product at its current slug; the storefront
        # sees the mismatch and 301s to the new URL.
        current = (
            SlugRedirect.objects.filter(old_slug=slug)
            .values_list("product__profile__slug", flat=True)
            .first()
        )
        if current is None or current == slug:
            raise NotFoundError
        return detail(current)
    product = profile.product
    variants = variants_by_product([product.pk], with_options=True)[product.pk]
    photos = photos_by_product([product.pk])[product.pk]
    card = product_card(
        profile,
        variants,
        photos,
        reviews.ratings_for([product.pk])[product.pk],
    )
    category = categories.visible().filter(productcategory__product=product).first()
    crumbs = [*category.get_ancestors(), category] if category is not None else []
    threshold = profile.low_stock_threshold
    options = page_options(product, variants)
    return {
        **card,
        "colours": page_colours(variants),
        "options": options,
        "description": product.description or "",
        "feed_group_id": catalog.feed_group_id(product.pk),
        "brand": (
            {
                "id": profile.brand_id,
                "name": profile.brand.name,
                "logo_url": profile.brand.logo_url(),
            }
            if profile.brand_id
            else None
        ),
        "breadcrumbs": [{"name": c.name, "slug": c.slug} for c in crumbs],
        "is_hygiene": product.product_class.profile.is_hygiene,
        "has_size_guide": size_guides.effective_guide(profile) is not None,
        "fit_note": (
            profile.fit_note
            if size_guides.has_size_option(product.product_class_id)
            else ""
        ),
        "attributes": attributes.blocks_for(product),
        "variants": [
            {
                "id": v["id"],
                "sku": v["sku"],
                "gtin": gtin.google_value(v["barcode"]),
                "colour": (
                    {
                        "id": v["colour"].pk,
                        "name": v["colour"].name,
                        "hex_code": v["colour"].hex_code,
                    }
                    if v["colour"] is not None
                    else None
                ),
                "size": v["size"],
                "option_value_ids": option_value_ids(v, options),
                "path": catalog.variant_path(profile.slug, option_pairs(v)),
                "price": variant_price(v, profile),
                "shelf_price": variant_shelf(v, profile)
                if profile.campaign_pct
                else None,
                "available": v["available"],
                "in_stock": v["available"] > 0,
                # "son N adet" is shown at or below the low-stock threshold.
                "remaining": (
                    v["available"] if 0 < v["available"] <= threshold else None
                ),
            }
            for v in variants
        ],
        "photos": [
            {
                "id": p.pk,
                "colour_id": p.colour_id,
                "option_value_id": p.option_value_id,
                "is_primary": p.is_primary,
                **(card_image([p]) or {"alt": "", "sizes": []}),
            }
            for p in photos
            if p.status == ProductPhoto.Status.READY
        ],
    }


# --- similar products ----------------------------------------------------------


# What each signal adds to a candidate's score. The order follows the spec (Category,
# then Brand, then shared attribute values, then a small price bonus), and a
# same-Category match outweighs everything below it.
SCORE_SAME_CATEGORY = 100
SCORE_SAME_BRAND = 10
SCORE_PER_SHARED_VALUE = 2
SCORE_CLOSE_PRICE = 1
CLOSE_PRICE_SPREAD = Decimal("0.3")  # within 30% either way
SIMILAR_MIN = 4  # fewer than this in the same Category widens to the parent Category
SIMILAR_MAX = 8
SIMILAR_CACHE_SECONDS = 60


def similar(slug: str) -> list[dict]:
    """The Products shown as similar to a published Product, best first, as cards.

    Cached briefly: the ranking is the heaviest query a product page makes, and a
    minute of staleness (stock, price, a new Product) is harmless. A Product that is
    not found is never cached.
    """
    key = f"similar:{slug}"
    cards = cache.get(key)
    if cards is None:
        cards = _similar(slug)
        cache.set(key, cards, SIMILAR_CACHE_SECONDS)
    return cards


def _similar(slug: str) -> list[dict]:
    profile = published().filter(slug=slug).first()
    if profile is None:
        raise NotFoundError
    own = list(categories.visible().filter(productcategory__product=profile.product_id))
    own_ids = [c.pk for c in own]
    candidates = _similar_candidates(profile, own_ids)
    if candidates.count() < SIMILAR_MIN:
        wide_ids = set(own_ids)
        for parent in {c.get_parent() for c in own} - {None}:
            wide_ids.update(categories.visible_ids_under(parent))
        candidates = _similar_candidates(profile, wide_ids)
    ranked = candidates.annotate(
        score=_similar_score(profile, own_ids),
        units_sold=_units_sold(),
    ).order_by("-score", "-units_sold", "-product_id")
    return cards_for(list(ranked[:SIMILAR_MAX]))


def _similar_candidates(
    profile: ProductProfile,
    category_ids: Iterable[int],
) -> QuerySet[ProductProfile]:
    """Other published Products with stock in any of the Categories."""
    return (
        published()
        .select_related("product")
        .exclude(product_id=profile.product_id)
        .filter(Exists(_variants(in_stock=True).filter(parent=OuterRef("product_id"))))
        .filter(
            Exists(
                ProductCategory.objects.filter(
                    product=OuterRef("product_id"),
                    category_id__in=list(category_ids),
                ),
            ),
        )
    )


def _similar_score(profile: ProductProfile, own_category_ids: list[int]) -> Any:
    same_category = Case(
        When(
            Exists(
                ProductCategory.objects.filter(
                    product=OuterRef("product_id"),
                    category_id__in=own_category_ids,
                ),
            ),
            then=SCORE_SAME_CATEGORY,
        ),
        default=0,
        output_field=IntegerField(),
    )
    same_brand = Case(
        When(brand_id=profile.brand_id, brand_id__isnull=False, then=SCORE_SAME_BRAND),
        default=0,
        output_field=IntegerField(),
    )
    own_options = list(
        AttributeValue.objects.filter(
            product_id=profile.product_id,
            option_id__isnull=False,
        ).values_list("option_id", flat=True),
    )
    shared = (
        AttributeValue.objects.filter(
            product=OuterRef("product_id"),
            option_id__in=own_options,
        )
        .values("product")
        .annotate(n=Count("pk"))
        .values("n")
    )
    own_price = profile.price_from
    close_price = Case(
        When(
            price_from__gte=own_price * (1 - CLOSE_PRICE_SPREAD),
            price_from__lte=own_price * (1 + CLOSE_PRICE_SPREAD),
            then=SCORE_CLOSE_PRICE,
        ),
        default=0,
        output_field=IntegerField(),
    )
    return (
        same_category
        + same_brand
        + Coalesce(Subquery(shared), 0) * SCORE_PER_SHARED_VALUE
        + close_price
    )


def cards_for(profiles: list[ProductProfile]) -> list[dict]:
    ids = [p.product_id for p in profiles]
    variants = variants_by_product(ids)
    photos = photos_by_product(ids)
    ratings = reviews.ratings_for(ids)
    return [
        product_card(
            p,
            variants[p.product_id],
            photos[p.product_id],
            ratings[p.product_id],
        )
        for p in profiles
    ]


RECENTLY_VIEWED_MAX = 12


def recently_viewed(slugs: list[str]) -> list[dict]:
    """Fresh cards for the slugs a browser kept, in the order it sent them.

    Unknown, unpublished and sold-out Products are left out. Nothing is cached, stored
    or logged: the list belongs to the Shopper's device.
    """
    if len(slugs) > RECENTLY_VIEWED_MAX:
        msg = f"At most {RECENTLY_VIEWED_MAX} Products can be requested."
        raise UnprocessableError(msg, fields={"slugs": [msg]})
    found = {p.slug: p for p in published().filter(slug__in=slugs)}
    ordered = [found[s] for s in dict.fromkeys(slugs) if s in found]
    return [card for card in cards_for(ordered) if not card["sold_out"]]
