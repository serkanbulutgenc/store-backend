"""The Shopper's basket over Oscar's Basket model.

The basket never reserves stock: it only checks that the units asked for exist right
now, on add and on quantity change. Prices are always the live shelf prices, so a basket
that sat for days shows today's numbers. Checkout re-validates everything at placement.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.db import transaction
from oscar.apps.basket.models import Basket as BasketModel
from oscar.apps.catalogue.models import Product

from store_backend.api.errors import BadRequestError
from store_backend.api.errors import ConflictError
from store_backend.api.errors import NotFoundError
from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import ProductStatus
from store_backend.services import basket_campaigns
from store_backend.services import browse
from store_backend.services import campaign_pricing
from store_backend.services import catalog
from store_backend.services import pricing
from store_backend.services import shop_settings
from store_backend.services import stock
from store_backend.services import variant_options
from store_backend.services import vouchers

if TYPE_CHECKING:
    from decimal import Decimal

    from oscar.apps.basket.models import Basket

    from store_backend.users.models import User

MAX_QUANTITY = 99
EMPTY_BASKET = "Sepetiniz boş."


def _available(variant: Product) -> int:
    return stock.units(stock.record_for(variant))


def _lock(basket: Basket) -> None:
    """Serialise concurrent changes to one basket (two tabs adding at once)."""
    if basket.id:
        # `request.basket` is a lazy proxy, so `type(basket)` is not the model.
        BasketModel.objects.select_for_update().filter(pk=basket.pk).first()


def _purchasable_variant(variant_id: int) -> Product:
    """A Variant of a published Product, or 404 (drafts and archived stay invisible)."""
    variant = (
        Product.objects.filter(
            pk=variant_id,
            structure=Product.CHILD,
            parent__profile__status=ProductStatus.PUBLISHED,
        )
        .select_related("variant_profile", "parent__profile")
        .first()
    )
    if variant is None:
        raise NotFoundError
    return variant


def _check_stock(variant: Product, wanted: int) -> None:
    available = _available(variant)
    if available == 0:
        msg = "Bu ürün tükendi."
        raise ConflictError(msg, code="sold_out", fields={"quantity": [msg]})
    if wanted > available:
        msg = f"Stokta en fazla {available} adet var."
        raise ConflictError(msg, code="insufficient_stock", fields={"quantity": [msg]})


@transaction.atomic
def add(basket: Basket, variant_id: int, quantity: int) -> None:
    """Add units; a line for the same Variant grows and the new total is checked."""
    _lock(basket)
    variant = _purchasable_variant(variant_id)
    existing = basket.lines.filter(product=variant).first() if basket.id else None
    wanted = quantity + (existing.quantity if existing else 0)
    if wanted > MAX_QUANTITY:
        msg = f"Bir üründen en fazla {MAX_QUANTITY} adet alınabilir."
        raise ConflictError(msg, code="quantity_limit", fields={"quantity": [msg]})
    _check_stock(variant, wanted)
    line, _ = basket.add_product(variant, quantity)
    _stamp(line, campaign_pricing.unit_price(variant))


def _stamp(line, unit: Decimal) -> None:
    """Record the unit price the Shopper saw, so a later change can be flagged."""
    rate = catalog.kdv_rate_for(line.product)
    line.price_incl_tax = unit
    line.price_excl_tax = pricing.split_kdv(unit, rate)[0]
    line.save(update_fields=["price_incl_tax", "price_excl_tax"])


def _line(basket: Basket, line_id: int):
    line = (
        basket.lines.filter(pk=line_id).select_related("product").first()
        if basket.id
        else None
    )
    if line is None:
        raise NotFoundError
    return line


@transaction.atomic
def set_quantity(basket: Basket, line_id: int, quantity: int) -> None:
    _lock(basket)
    line = _line(basket, line_id)
    # Lowering is always allowed, so a Shopper can fix a line that outgrew its stock.
    if quantity > line.quantity:
        _check_stock(_purchasable_variant(line.product_id), quantity)
    line.quantity = quantity
    line.save(update_fields=["quantity"])
    # Changing a line is the Shopper seeing its current price.
    _stamp(line, campaign_pricing.unit_price(line.product))


def remove(basket: Basket, line_id: int) -> None:
    _line(basket, line_id).delete()


def _problem(variant: Product | None, quantity: int, available: int) -> str | None:
    if variant is None:
        return "unavailable"
    if available == 0:
        return "sold_out"
    if quantity > available:
        return "insufficient_stock"
    return None


def _items_total(basket: Basket) -> Decimal:
    lines = (
        list(
            basket.lines.select_related(
                "product__variant_profile",
                "product__parent__profile",
            ),
        )
        if basket.id
        else []
    )
    prices = campaign_pricing.unit_prices(line.product for line in lines)
    return sum(
        (prices[line.product_id] * line.quantity for line in lines),
        pricing.ZERO,
    )


def _voucher_view(
    basket: Basket,
    subtotal: Decimal,
    after_campaign: Decimal,
) -> dict | None:
    voucher = basket.vouchers.first() if basket.id else None
    if voucher is None:
        return None
    offer = voucher.offers.get()
    minimum = offer.condition.value
    owner = basket.owner
    problem = None
    try:
        vouchers.validate(
            voucher.code,
            user=owner,
            email=owner.email if owner else "",
        )
    except vouchers.VoucherError as error:
        problem = error.reason.value
    if problem is None and subtotal < minimum:
        problem = vouchers.Reason.MINIMUM.value
    benefit = offer.benefit
    return {
        "code": voucher.code,
        "discount": (
            pricing.ZERO
            if problem
            else pricing.voucher_discount(after_campaign, benefit.type, benefit.value)
        ),
        "minimum": minimum or None,
        "problem": problem,
    }


def _voucher_refused(reason: vouchers.Reason) -> UnprocessableError:
    return UnprocessableError(
        "Kupon kodu kullanılamıyor.",
        code="voucher_invalid",
        fields={"voucher_code": [reason.value]},
    )


def apply_voucher(basket: Basket, code: str, user: User | None) -> None:
    """Attach the Voucher a Shopper typed to their basket, replacing any earlier one.

    A Guest's email is not known yet, so "once per Customer" is checked again, with the
    email, when the Order is placed.
    """
    if not basket.id or not basket.lines.exists():
        raise BadRequestError(EMPTY_BASKET, code="basket_empty")
    try:
        voucher = vouchers.validate(code, user=user, email=user.email if user else "")
        vouchers.check_minimum(voucher, _items_total(basket))
    except vouchers.VoucherError as error:
        raise _voucher_refused(error.reason) from error
    basket.vouchers.set([voucher])


def remove_voucher(basket: Basket) -> None:
    """Take the Voucher off the basket; harmless when there is none."""
    if basket.id:
        basket.vouchers.clear()


def view(basket: Basket) -> dict:
    """The basket as the storefront shows it: lines with live prices, and the subtotal.

    A line whose Product was unpublished or sold out stays visible with a `problem`, so
    the Shopper can see and remove it; checkout refuses to proceed while any remain.
    """
    lines = (
        list(
            basket.lines.select_related(
                "product__variant_profile__colour",
                "product__parent__profile__brand",
                "product__parent__product_class__profile",
            ).order_by("date_created", "pk"),
        )
        if basket.id
        else []
    )
    parent_ids = list({line.product.parent_id for line in lines})
    photos = browse.photos_by_product(parent_ids)
    records = stock.records_for([line.product_id for line in lines])
    prices = campaign_pricing.unit_prices(line.product for line in lines)
    shown = variant_options.of_variants([line.product_id for line in lines])
    out = []
    subtotal = pricing.ZERO
    for line in lines:
        variant = line.product
        profile = variant.variant_profile
        parent = variant.parent
        published = parent.profile.status == ProductStatus.PUBLISHED
        available = stock.units(records.get(variant.pk))
        unit = prices[variant.pk]
        seen = line.price_incl_tax
        changed = seen is not None and pricing.kurus(seen) != unit
        total = unit * line.quantity
        subtotal += total
        value_ids = {o["value_id"] for o in shown[variant.pk]}
        coloured = [
            p
            for p in photos[parent.pk]
            if p.status == p.Status.READY
            and (
                p.option_value_id in value_ids
                if p.option_value_id is not None
                else p.colour_id is not None and p.colour_id == profile.colour_id
            )
        ]
        out.append(
            {
                "id": line.pk,
                "variant_id": variant.pk,
                "sku": profile.sku,
                "title": parent.title,
                "slug": parent.profile.slug,
                "colour": variant_options.colour_of(shown[variant.pk]),
                "size": profile.size,
                "options": shown[variant.pk],
                "image": browse.card_image(coloured or photos[parent.pk]),
                "quantity": line.quantity,
                "unit_price": unit,
                "price_changed": changed,
                "previous_unit_price": pricing.kurus(seen) if changed else None,
                "line_total": total,
                "available": available,
                "is_hygiene": parent.product_class.profile.is_hygiene,
                "problem": _problem(
                    variant if published else None,
                    line.quantity,
                    available,
                ),
            },
        )
    # The Basket Campaign is decided on the items at Campaign prices, before a Voucher.
    # The destination is not known here, so free shipping is judged on the flat fee.
    applied = basket_campaigns.applied(subtotal, shop_settings.get().shipping_fee)
    off = sum((a.discount for a in applied), pricing.ZERO)
    return {
        "lines": out,
        "item_count": sum(line["quantity"] for line in out),
        "subtotal": subtotal,
        "has_problems": any(line["problem"] for line in out),
        "campaigns": basket_campaigns.applied_views(applied),
        "voucher": _voucher_view(basket, subtotal, subtotal - off),
    }
