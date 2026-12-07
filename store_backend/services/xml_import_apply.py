"""Applying an XML import: create the ticked items as draft Products, in chunks.

`start` plans the uploaded file again (so a stale preview cannot sneak in), keeps the
ticked items' plan on an `ImportRun` and queues the first chunk. Each chunk creates up
to `CHUNK` items, each in its own transaction: good items apply, a bad one is listed
with its reason and leaves nothing behind. A chunk stops early when its time budget is
spent (the global Celery soft limit is 60 s), and the next one carries on.

Stock follows the source: "my stock" sets a new Variant's stock through `stock.adjust`
(audited); "their stock" never touches it. Linked Variants (barcode already in the shop)
are remembered under the source's code and otherwise left alone.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict
from decimal import Decimal
from typing import TYPE_CHECKING

from django.db import IntegrityError
from django.db import transaction
from django.utils import timezone
from oscar.apps.catalogue.models import Category
from oscar.apps.catalogue.models import ProductClass

from store_backend.api.errors import ApiError
from store_backend.catalog.models import Brand
from store_backend.catalog.models import Colour
from store_backend.catalog.models import ImportedItem
from store_backend.catalog.models import ImportedVariant
from store_backend.catalog.models import ImportRun
from store_backend.catalog.models import VariantProfile
from store_backend.services import audit
from store_backend.services import catalog
from store_backend.services import stock
from store_backend.services import xml_import

if TYPE_CHECKING:
    from store_backend.catalog.models import ImportSource
    from store_backend.users.models import User

logger = logging.getLogger(__name__)

CHUNK = 50
BUDGET_SECONDS = 40  # a chunk stops after this long; the global soft limit is 60 s


def start(actor: User, source: ImportSource, raw: bytes, codes: list[str]) -> ImportRun:
    """Plan the file, keep what was ticked and create the run (nothing made yet)."""
    planned = xml_import.plan(source, raw)
    by_code = {item.code: item for item in planned.items}
    ticked = list(dict.fromkeys(codes))
    results = []
    payload = []
    for code in ticked:
        item = by_code.get(code)
        if item is None:
            results.append(_result(code, "", "skipped", "Kod dosyada yok."))
        elif item.status in (xml_import.NEW, xml_import.LINKED):
            payload.append(asdict(item))
        else:
            reason = " ".join(item.reasons) or "Alınamaz."
            results.append(_result(code, item.title, "skipped", reason))
    run = ImportRun.objects.create(
        source=source,
        created_by=actor,
        payload=payload,
        total=len(ticked),
        done=len(results),
        results=results,
    )
    transaction.on_commit(lambda: _enqueue(run.pk))
    return run


def _enqueue(run_id: int) -> None:
    from store_backend.catalog.tasks import import_chunk  # noqa: PLC0415

    import_chunk.delay(run_id)


def fail(run_id: int) -> None:
    """A chunk crashed: say so on the run instead of leaving it running forever."""
    ImportRun.objects.filter(pk=run_id).exclude(status=ImportRun.Status.DONE).update(
        status=ImportRun.Status.FAILED,
        finished_at=timezone.now(),
    )


def _result(code: str, title: str, outcome: str, reason: str = "") -> dict:
    return {"code": code, "title": title, "outcome": outcome, "reason": reason}


def process_chunk(run_id: int) -> bool:
    """Create the next items of a run. True when more remain (queue another chunk)."""
    with transaction.atomic():
        run = ImportRun.objects.select_for_update().get(pk=run_id)
        if run.status == ImportRun.Status.DONE:
            return False
        run.status = ImportRun.Status.RUNNING
        deadline = time.monotonic() + BUDGET_SECONDS
        offset = run.done - (run.total - len(run.payload))  # items already created
        batch = run.payload[offset : offset + CHUNK]
        for item in batch:
            run.results.append(_apply_item(run, item))
            run.done += 1
            if time.monotonic() > deadline:
                break
        remaining = run.total - run.done
        if remaining <= 0:
            _finish(run)
        run.save()
    return remaining > 0


def _finish(run: ImportRun) -> None:
    run.status = ImportRun.Status.DONE
    run.payload = []
    run.finished_at = timezone.now()
    counts: dict[str, int] = {}
    for result in run.results:
        counts[result["outcome"]] = counts.get(result["outcome"], 0) + 1
    audit.record(
        run.created_by,
        audit.Action.CATALOGUE_IMPORT,
        target=("catalogue_import", run.source.name),
        summary=(
            f"XML içe aktarma: {run.source.name} "
            f"({counts.get('created', 0)} yeni, {counts.get('linked', 0)} bağlanan, "
            f"{counts.get('skipped', 0) + counts.get('failed', 0)} alınmayan ürün)"
        ),
        after={"source": run.source.name, **counts},
    )


def _apply_item(run: ImportRun, item: dict) -> dict:
    try:
        with transaction.atomic():
            outcome = _create(run, item)
    except (ApiError, IntegrityError) as error:
        return _result(item["code"], item["title"], "failed", _reason(error))
    except Exception:
        logger.exception("XML import: item %s failed", item["code"])
        return _result(item["code"], item["title"], "failed", "Beklenmeyen bir hata.")
    return _result(item["code"], item["title"], outcome)


def _reason(error: Exception) -> str:
    if isinstance(error, IntegrityError):
        return "Bu kod ya da kayıt zaten var."
    fields = getattr(error, "fields", None) or {}
    for messages in fields.values():
        if messages:
            return str(messages[0])
    return str(getattr(error, "message", "") or error)


def _brand(name: str | None) -> Brand | None:
    if not name:
        return None
    found = Brand.objects.filter(name__iexact=name).first()
    return found or catalog.create_brand(name)


def _create(run: ImportRun, item: dict) -> str:
    source = run.source
    if item["status"] == xml_import.LINKED:
        return _link(source, item)
    product = catalog.create_product(
        title=item["title"],
        product_class=ProductClass.objects.get(pk=item["product_class_id"]),
        category=Category.objects.get(pk=item["category_id"]),
        shelf_price=Decimal(item["price"]),
        brand=_brand(item["brand"]),
        description=item["description"],
        gender=item["gender"] or None,
        age_group=item["age_group"] or None,
    )
    ImportedItem.objects.create(source=source, code=item["code"], product=product)
    for planned in item["variants"]:
        variant = catalog.create_variant(
            product,
            colour=Colour.objects.get(pk=planned["colour_id"]),
            size=planned["size"],
            barcode=planned["barcode"],
            price_override=Decimal(planned["price"]) if planned["price"] else None,
        )
        ImportedVariant.objects.create(
            source=source,
            code=planned["code"],
            variant=variant,
        )
        if planned["stock_applies"] and planned["file_stock"]:
            stock.adjust(
                run.created_by,
                variant,
                delta=planned["file_stock"],
                reason=f"XML içe aktarma: {source.name}",
            )
    return "created"


def _link(source: ImportSource, item: dict) -> str:
    """Remember the item's Variants that exist by barcode; create nothing else."""
    parent = None
    for planned in item["variants"]:
        if not planned["barcode_exists"]:
            continue
        profile = VariantProfile.objects.select_related("parent").get(
            barcode=planned["barcode"],
        )
        ImportedVariant.objects.create(
            source=source,
            code=planned["code"],
            variant=profile.product,
        )
        parent = parent or profile.parent
    ImportedItem.objects.create(source=source, code=item["code"], product=parent)
    return "linked"
