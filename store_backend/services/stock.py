# ruff: noqa: EM101, TRY003
"""Stock: what is free to sell, which record counts, reservations, adjustments and
the low-stock digest.

A Variant's stock is its first `StockRecord` by id (the record Oscar's strategy
uses). Free to sell is on hand minus what open Orders have reserved (`num_allocated`).
Placing an Order reserves units; cancelling releases them; shipping consumes them.
Whenever rows are locked, they are locked in primary-key order, so two Orders that
share Variants cannot deadlock.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import F
from django.db.models.functions import Coalesce
from oscar.apps.catalogue.models import Product
from oscar.apps.partner.exceptions import InvalidStockAdjustment
from oscar.apps.partner.models import StockRecord

from store_backend.api.errors import ConflictError
from store_backend.api.errors import UnprocessableError
from store_backend.services import audit
from store_backend.services import outbox
from store_backend.services import product_dates
from store_backend.services import variant_options

if TYPE_CHECKING:
    from collections.abc import Iterable
    from collections.abc import Iterator

    from django.db.models import Expression
    from django.db.models import QuerySet
    from oscar.apps.order.models import Line
    from oscar.apps.order.models import Order

    from store_backend.users.models import User

MIN_REASON_LENGTH = 3


def units(record: StockRecord | None) -> int:
    """Units free to sell: on hand minus what open Orders have reserved."""
    if record is None:
        return 0
    return max(record.num_in_stock - (record.num_allocated or 0), 0)


_free = units  # `restock` has a parameter named `units`


def available_sql(prefix: str = "") -> Expression:
    """`units` as a SQL expression; `prefix` is the path to the stock record columns
    (`"stockrecords__"` from a Variant, `"product__stockrecords__"` from its profile).
    Unlike `units` it can go negative; filter on it with `> 0` or `<= threshold`."""
    return F(f"{prefix}num_in_stock") - Coalesce(F(f"{prefix}num_allocated"), 0)


def is_low(record: StockRecord | None, threshold: int) -> bool:
    """At or below the low-stock threshold, counting reserved units as gone."""
    if record is None:
        return threshold >= 0
    return record.num_in_stock - (record.num_allocated or 0) <= threshold


def record_for(variant: Product) -> StockRecord | None:
    """The stock record that counts for this Variant, or None."""
    return StockRecord.objects.filter(product=variant).order_by("pk").first()


def records_for(
    variant_ids: Iterable[int],
    *,
    lock: bool = False,
) -> dict[int, StockRecord]:
    """The stock record that counts for each Variant id. `lock=True` row-locks them
    (in primary-key order) for the rest of the transaction."""
    records = StockRecord.objects.filter(product_id__in=list(variant_ids))
    if lock:
        records = records.select_for_update()
    found: dict[int, StockRecord] = {}
    for record in records.order_by("pk"):
        found.setdefault(record.product_id, record)  # lowest pk wins
    return found


def _reserved(order: Order) -> list[tuple[StockRecord, int]]:
    """(stock record, quantity) for each line of the Order, locked in pk order."""
    quantities: dict[int, int] = {}
    for line in order.lines.all():
        if line.stockrecord_id is not None:
            quantities[line.stockrecord_id] = (
                quantities.get(line.stockrecord_id, 0) + line.quantity
            )
    records = StockRecord.objects.select_for_update().filter(pk__in=quantities)
    return [(r, quantities[r.pk]) for r in records.order_by("pk")]


def _after_change(record: StockRecord, before: int) -> None:
    """Act on a Variant selling out or coming back: `before` is its free units before
    the write. Coming back fires the Stock alerts; either one dates the Product.

    Every path that changes free stock calls this (not a database signal), inside its
    own transaction, so both commit with the stock they are about.
    """
    if (before == 0) == (units(record) == 0):
        return
    product_dates.touch(record.product.parent_id)
    if before == 0:
        from store_backend.services import stock_alerts  # noqa: PLC0415

        stock_alerts.notify_back(record.product)


@contextmanager
def watched(record: StockRecord) -> Iterator[None]:
    """For a stock write this module does not make itself (Oscar reserving units at
    checkout): act if the Variant sold out in it."""
    record.refresh_from_db(fields=["num_in_stock", "num_allocated"])
    before = units(record)
    yield
    record.refresh_from_db(fields=["num_in_stock", "num_allocated"])
    _after_change(record, before)


def release(order: Order) -> None:
    """Give an Order's reserved units back (it was cancelled)."""
    for record, quantity in _reserved(order):
        before = units(record)
        record.cancel_allocation(quantity)
        _after_change(record, before)


def consume(order: Order) -> None:
    """Take an Order's units off the shelf and off the reservation (it shipped)."""
    for record, quantity in _reserved(order):
        try:
            record.consume_allocation(quantity)
        except InvalidStockAdjustment:
            raise ConflictError(
                "Stok kaydı bu siparişi göndermek için yetersiz. Stoğu kontrol edin.",
                code="stock_mismatch",
            ) from None


def restock(
    actor: User,
    units: Iterable[tuple[Line, int]],
    *,
    reason: str,
) -> None:
    """Put returned units back on the shelf: `(Order line, quantity)` pairs.

    The units go back to the stock record the line was sold from, locked in
    primary-key order like every other stock write. Each record gets a stock
    adjustment entry, so the stock history shows returns like any other change.
    """
    quantities: dict[int, int] = {}
    for line, quantity in units:
        if line.stockrecord_id is None:
            msg = f"{line.title} için stok kaydı bulunamadı."
            raise ConflictError(msg, code="stock_record_missing")
        quantities[line.stockrecord_id] = (
            quantities.get(line.stockrecord_id, 0) + quantity
        )
    # Lock the stock rows only (`of`): the joined variant profile is a nullable side.
    records = (
        StockRecord.objects.select_for_update(of=("self",))
        .select_related("product__variant_profile")
        .filter(pk__in=quantities)
    )
    for record in records.order_by("pk"):
        before = record.num_in_stock
        free_before = _free(record)
        record.num_in_stock += quantities[record.pk]
        record.save(update_fields=["num_in_stock"])
        _after_change(record, free_before)
        audit.record(
            actor,
            audit.Action.STOCK_ADJUSTMENT,
            target=record.product,
            summary=(
                f"{record.product.variant_profile.sku}: "
                f"{quantities[record.pk]:+d} ({reason})"
            ),
            before={"num_in_stock": before},
            after={"num_in_stock": record.num_in_stock, "reason": reason},
        )


def _invalid(field: str, message: str) -> UnprocessableError:
    return UnprocessableError(message, fields={field: [message]})


@transaction.atomic
def adjust(actor: User, variant: Product, *, delta: int, reason: str) -> StockRecord:
    """Add `delta` (negative to remove) to a Variant's on-hand stock, with a reason.

    On-hand stock cannot go below zero. Units reserved by open Orders are not
    subtracted: staff count the shelf, and reservations sit on top of that count.
    """
    reason = reason.strip()
    if len(reason) < MIN_REASON_LENGTH:
        raise _invalid("reason", "Bir neden yazın.")
    if delta == 0:
        raise _invalid("delta", "Değişiklik miktarı sıfır olamaz.")
    record = records_for([variant.pk], lock=True)[variant.pk]
    new_level = record.num_in_stock + delta
    if new_level < 0:
        raise _invalid("delta", "Stok sıfırın altına düşemez.")
    before = record.num_in_stock
    free_before = units(record)
    record.num_in_stock = new_level
    record.save(update_fields=["num_in_stock"])
    _after_change(record, free_before)
    audit.record(
        actor,
        audit.Action.STOCK_ADJUSTMENT,
        target=variant,
        summary=f"{variant.variant_profile.sku}: {delta:+d} ({reason})",
        before={"num_in_stock": before},
        after={"num_in_stock": new_level, "reason": reason},
    )
    return record


@transaction.atomic
def adjust_many(
    actor: User,
    product: Product,
    *,
    changes: dict[int, int],
    reason: str,
) -> list[StockRecord]:
    """Apply `{variant id: delta}` to the Variants of one Product, all or nothing.

    Zero deltas write nothing; every other change goes through `adjust`, so each
    one is audited with the reason. Variants of other Products are refused.
    """
    reason = reason.strip()
    if len(reason) < MIN_REASON_LENGTH:
        raise _invalid("reason", "Bir neden yazın.")
    variants = {
        v.pk: v
        for v in Product.objects.select_related("variant_profile").filter(
            parent=product,
            pk__in=list(changes),
        )
    }
    if set(changes) - set(variants):
        raise _invalid("cells", "Varyant bu ürüne ait değil.")
    return [
        adjust(actor, variants[pk], delta=delta, reason=reason)
        for pk, delta in sorted(changes.items())
        if delta != 0
    ]


def low_stock_variants() -> QuerySet[Product]:
    """Variants of non-archived Products at or below their Product's threshold."""
    return (
        Product.objects.filter(structure=Product.CHILD)
        .exclude(parent__profile__status="archived")
        .annotate(
            free=available_sql("stockrecords__"),
        )
        .filter(free__lte=F("parent__profile__low_stock_threshold"))
        .select_related("variant_profile__colour", "parent__profile")
        .order_by("free", "variant_profile__sku")
    )


def send_low_stock_digest() -> int:
    """Email the configured recipients one list of low variants. Returns the count."""
    rows = [
        {
            "title": v.parent.title,
            "colour": variant_options.colour_of(shown)["name"],
            "size": v.variant_profile.size,
            "options_text": variant_options.text(shown),
            "sku": v.variant_profile.sku,
            "on_hand": v.free,
        }
        for v in low_stock_variants()
        for shown in (variant_options.of_variant(v),)
    ]
    if rows:
        outbox.notify_staff("low_stock_digest", {"rows": rows, "count": len(rows)})
    return len(rows)
