"""Response view-models for the Dashboard catalog API: plain dicts that the Ninja
schemas validate. Handlers call these; they hold no HTTP or schema code.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import OptionMeaning
from store_backend.catalog.sizes import sizes_for
from store_backend.services import attributes
from store_backend.services import campaign_pricing
from store_backend.services import catalog
from store_backend.services import catalog_policy
from store_backend.services import categories
from store_backend.services import google_taxonomy
from store_backend.services import gtin
from store_backend.services import media
from store_backend.services import stock
from store_backend.services import stock_alerts
from store_backend.services import variant_options

if TYPE_CHECKING:
    from oscar.apps.catalogue.models import Category
    from oscar.apps.catalogue.models import Product
    from oscar.apps.catalogue.models import ProductClass

    from store_backend.catalog.models import Brand
    from store_backend.catalog.models import CategoryProfile
    from store_backend.catalog.models import Colour
    from store_backend.catalog.models import OptionValue
    from store_backend.catalog.models import ProductPhoto


def named(obj: Any) -> dict | None:
    return None if obj is None else {"id": obj.pk, "name": obj.name}


def brand_dict(b: Brand, menu_counts: dict[int, int]) -> dict:
    return {
        "id": b.pk,
        "name": b.name,
        "own_brand": b.own_brand,
        "menu_item_count": menu_counts.get(b.pk, 0),
        "logo_status": b.logo_status,
        "logo_url": b.logo_url(),
        "logo_error": b.logo_error,
    }


def colour_dict(c: Colour) -> dict:
    return {
        "id": c.pk,
        "name": c.name,
        "code": c.code,
        "hex_code": c.hex_code,
        "is_active": c.is_active,
    }


def category_dict(
    c: Category,
    product_counts: dict[int, int] | None = None,
    menu_counts: dict[int, int] | None = None,
    google_choices: dict[str, int] | None = None,
) -> dict:
    """`product_counts` and `menu_counts` (category id -> direct Products / Menu
    items) save a query per row when a whole list is built; a single Category counts
    its own."""
    p = categories.profile_of(c)
    if product_counts is None:
        product_counts = categories.product_counts([c.pk])
    menu_item_count = (
        categories.menu_item_count(c)
        if menu_counts is None
        else menu_counts.get(c.pk, 0)
    )
    return {
        "id": c.pk,
        "name": c.name,
        "slug": c.slug,
        "parent_id": c.get_parent().pk if c.depth > 1 else None,
        "depth": c.depth,
        "child_count": c.numchild,
        "product_count": product_counts.get(c.pk, 0),
        "menu_item_count": menu_item_count,
        "sort_order": p.sort_order,
        "is_hidden": p.is_hidden,
        "show_on_home": p.show_on_home,
        "home_order": p.home_order,
        "description": p.description,
        "seo_title": p.seo_title,
        "seo_description": p.seo_description,
        "google_category": google_category_dict(
            categories.google_category_for(c, google_choices),
        ),
        "image": category_image_dict(p),
    }


def google_category_dict(found: tuple[int, bool] | None) -> dict | None:
    if found is None:
        return None
    ident, inherited = found
    entry = google_taxonomy.get(ident)
    # An ID the list no longer has is kept and shown by its number.
    return {
        "id": ident,
        "path": entry.path if entry else f"{ident} (bilinmiyor)",
        "inherited": inherited,
    }


def category_image_dict(p: CategoryProfile) -> dict | None:
    if not p.image_original:
        return None
    return {
        "status": p.image_status,
        "alt_text": p.image_alt,
        "original_url": media.media_url(p.image_original),
        "width": p.image_width,
        "height": p.image_height,
        "derivatives": p.image_derivative_urls(),
        "error": p.image_error,
    }


def class_option_dicts(pc: ProductClass) -> list[dict]:
    """The class's Options in order, each with its values for a picker."""
    picks = (
        ClassOption.objects.filter(product_class=pc)
        .select_related("option")
        .prefetch_related("option__values")
        .order_by("position")
    )
    out = []
    for pick in picks:
        is_colour = pick.option.meaning == OptionMeaning.COLOUR
        out.append(
            {
                "id": pick.option_id,
                "name": pick.option.name,
                "meaning": pick.option.meaning,
                "changes_photos": pick.changes_photos,
                "values": [
                    {
                        "id": v.pk,
                        "name": v.name,
                        "hex_code": (v.hex_code or None) if is_colour else None,
                        "is_active": v.is_active,
                    }
                    for v in pick.option.values.all()
                ],
            },
        )
    return out


def product_class_dict(pc: ProductClass, product_count: int | None = None) -> dict:
    return {
        "options": class_option_dicts(pc),
        "id": pc.pk,
        "name": pc.name,
        "size_scheme": pc.profile.size_scheme,
        "sizes": sizes_for(pc.profile.size_scheme),
        "default_kdv_rate": pc.profile.default_kdv_rate,
        "is_hygiene": pc.profile.is_hygiene,
        "default_desi": pc.profile.default_desi,
        "default_gender": pc.profile.default_gender or None,
        "default_age_group": pc.profile.default_age_group or None,
        "product_count": product_count,
    }


def variant_dicts(variants) -> list[dict]:
    """`variant_dict` for each, with the waiting counts in one query."""
    variants = list(variants)
    counts = stock_alerts.waiting_counts(v.pk for v in variants)
    return [variant_dict(v, waiting=counts.get(v.pk, 0)) for v in variants]


def variant_dict(v: Product, waiting: int | None = None) -> dict:
    vp = v.variant_profile
    records = list(v.stockrecords.all())
    record = records[0] if records else None
    on_hand = record.num_in_stock if record else 0
    allocated = (record.num_allocated or 0) if record else 0
    threshold = v.parent.profile.low_stock_threshold
    return {
        "id": v.pk,
        "product_id": v.parent_id,
        "sku": vp.sku,
        "barcode": vp.barcode,
        "barcode_is_valid_gtin": (
            None if not vp.barcode else gtin.is_valid_gtin(vp.barcode)
        ),
        "colour": colour_dict(vp.colour) if vp.colour else None,
        "size": vp.size,
        "options": variant_options.of_variant(v),
        "price_override": vp.price_override,
        "stock": {
            "on_hand": on_hand,
            "allocated": allocated,
            "waiting": (
                stock_alerts.waiting_counts([v.pk]).get(v.pk, 0)
                if waiting is None
                else waiting
            ),
        },
        "is_low_stock": stock.is_low(record, threshold),
    }


def product_dict(user: Any, product: Product) -> dict:
    """The full Product payload; Owner-only fields are omitted for other users."""
    profile = product.profile
    variants = (
        product.children.select_related("variant_profile__colour", "parent__profile")
        .prefetch_related("stockrecords")
        .order_by("variant_profile__colour__name", "pk")
    )
    payload: dict[str, Any] = {
        "id": product.pk,
        "title": product.title,
        "slug": profile.slug,
        "status": profile.status,
        "product_class": product_class_dict(product.product_class),
        "category": named(product.categories.first()),
        "brand": named(profile.brand),
        "shelf_price": profile.shelf_price,
        "old_price": profile.old_price,
        "kdv_rate": catalog.kdv_rate_for(product),
        "low_stock_threshold": profile.low_stock_threshold,
        "desi": profile.desi,
        "gender": catalog.gender_for(product),
        "gender_inherited": not profile.gender,
        "age_group": catalog.age_group_for(product),
        "age_group_inherited": not profile.age_group,
        "keep_out_of_google": profile.keep_out_of_google,
        "description": product.description or "",
        "size_guide": profile.size_guide or None,
        "fit_note": profile.fit_note,
        "variants": variant_dicts(variants),
        "attribute_values": attributes.values_for(product),
        "cost_price": profile.cost_price,
        "menu_item_count": catalog.product_menu_items(product),
        "campaign": campaign_pricing.winner_dict(
            campaign_pricing.winners([product.pk]).get(product.pk),
        ),
    }
    return catalog_policy.omit_owner_fields(user, payload)


def list_context(rows: list[Product]) -> dict[int, campaign_pricing.Winner]:
    """What a page of list rows needs, looked up once for the page."""
    return campaign_pricing.winners([p.pk for p in rows])


def list_dict(p: Product, winners: dict[int, campaign_pricing.Winner]) -> dict:
    children = list(p.children.all())
    categories = list(p.categories.all())
    return {
        "id": p.pk,
        "title": p.title,
        "slug": p.profile.slug,
        "status": p.profile.status,
        "category": named(categories[0]) if categories else None,
        "shelf_price": p.profile.shelf_price,
        "variant_count": len(children),
        "stock_total": sum(
            r.num_in_stock for c in children for r in c.stockrecords.all()
        ),
        "menu_item_count": p.menu_item_count,
        "campaign": campaign_pricing.winner_dict(winners.get(p.pk)),
    }


def low_stock_dict(v: Product) -> dict:
    return {
        "variant_id": v.pk,
        "product_id": v.parent_id,
        "product_title": v.parent.title,
        "sku": v.variant_profile.sku,
        "colour": v.variant_profile.colour.name if v.variant_profile.colour else "",
        "size": v.variant_profile.size,
        "options": variant_options.of_variant(v),
        "on_hand": v.free,
        "threshold": v.parent.profile.low_stock_threshold,
    }


def _value_dict(value: OptionValue | None) -> dict | None:
    if value is None:
        return None
    is_colour = value.option.meaning == OptionMeaning.COLOUR
    return {
        "id": value.pk,
        "name": value.name,
        "hex_code": (value.hex_code or None) if is_colour else None,
    }


def value_dicts(values: list[OptionValue]) -> list[dict]:
    """Option values as a Variant lists them, for a combination that was skipped."""
    return [
        {
            "option_id": v.option_id,
            "value_id": v.pk,
            "name": v.option.name,
            "value": v.name,
            "meaning": v.option.meaning,
            "hex_code": (v.hex_code or None)
            if v.option.meaning == OptionMeaning.COLOUR
            else None,
        }
        for v in values
    ]


def image_dict(image: ProductPhoto) -> dict:
    return {
        "id": image.pk,
        "product_id": image.product_id,
        "colour": colour_dict(image.colour) if image.colour else None,
        "option_value": _value_dict(image.option_value),
        "sort_order": image.sort_order,
        "is_primary": image.is_primary,
        "status": image.status,
        "alt_text": image.effective_alt_text,
        "custom_alt_text": image.alt_text,
        "original_url": media.media_url(image.original),
        "width": image.width,
        "height": image.height,
        "derivatives": image.derivative_urls(),
        "error": image.error,
    }
