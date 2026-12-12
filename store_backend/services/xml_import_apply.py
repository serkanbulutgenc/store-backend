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

import io
import logging
import time
from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from django.db import IntegrityError
from django.db import transaction
from django.utils import timezone
from oscar.apps.catalogue.models import Category
from oscar.apps.catalogue.models import Product
from oscar.apps.catalogue.models import ProductClass

from store_backend.api.errors import ApiError
from store_backend.api.errors import ConflictError
from store_backend.catalog.models import Brand
from store_backend.catalog.models import Colour
from store_backend.catalog.models import ImportedItem
from store_backend.catalog.models import ImportedVariant
from store_backend.catalog.models import ImportRun
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import VariantProfile
from store_backend.services import audit
from store_backend.services import catalog
from store_backend.services import media
from store_backend.services import safe_fetch
from store_backend.services import stock
from store_backend.services import xml_import

if TYPE_CHECKING:
    from store_backend.catalog.models import ImportSource
    from store_backend.users.models import User

logger = logging.getLogger(__name__)

CHUNK = 50
PHOTO_CHUNK = 10  # photos per chunk; each may take up to PHOTO_DEADLINE seconds
PHOTO_DEADLINE = 15.0
PHOTO_TYPES = ("image/jpeg", "image/png", "image/webp")
STALE_AFTER = timedelta(hours=2)  # a run unfinished this long no longer blocks others
CHANGES = ("created", "updated", "linked")  # outcomes that changed a Product
BUDGET_SECONDS = 40  # a chunk stops after this long; the global soft limit is 60 s


def start(actor: User, source: ImportSource, raw: bytes, codes: list[str]) -> ImportRun:
    """Plan the file, keep what was ticked and create the run (nothing made yet).

    When the safety brake trips, the run is stopped on the spot: nothing is applied, not
    even what was ticked, and the reasons are kept on the run for the Dashboard.
    """
    return start_planned(actor, source, xml_import.plan(source, raw), codes)


def _going(source: ImportSource):
    """The source's runs that are still queued or running (not stale ones)."""
    return ImportRun.objects.filter(
        source=source,
        status__in=(ImportRun.Status.QUEUED, ImportRun.Status.RUNNING),
        created_at__gt=timezone.now() - STALE_AFTER,
    )


def busy(source: ImportSource) -> bool:
    """True while a run of this source is going: a second one must not start."""
    return _going(source).exists()


def _claim(source: ImportSource) -> None:
    """Under the source's row lock: retire stale runs, refuse if one is still going.

    The lock makes two starts of one source take turns, so both cannot pass the check.
    """
    type(source).objects.select_for_update().get(pk=source.pk)
    ImportRun.objects.filter(
        source=source,
        status__in=(ImportRun.Status.QUEUED, ImportRun.Status.RUNNING),
        created_at__lte=timezone.now() - STALE_AFTER,
    ).update(
        status=ImportRun.Status.FAILED,
        finished_at=timezone.now(),
        stopped_reasons=["Çalışma yanıt vermedi; başarısız sayıldı."],
    )
    if _going(source).exists():
        msg = "Bu kaynağın bir içe aktarması sürüyor; bitmesini bekleyin."
        raise ConflictError(msg, code="import_running")


@transaction.atomic
def delete_source(actor: User, source: ImportSource) -> None:
    """Delete an Import source (ADR 0005): audited, and never under a going run.

    Its Products stay; the run history and the codes that tied them to it go. The
    address is left out of the Audit log because it carries a token.
    """
    _claim(source)  # the same lock a start takes, so the two cannot cross
    audit.record(
        actor,
        audit.Action.IMPORT_SOURCE_DELETED,
        target=source,
        summary=f"XML kaynağı silindi: {source.name}",
        before={
            "name": source.name,
            "linked_products": source.imported_items.count(),
        },
    )
    source.delete()


@transaction.atomic
def start_planned(  # noqa: PLR0913
    actor: User | None,
    source: ImportSource,
    planned: xml_import.Plan,
    codes: list[str],
    *,
    trigger: str = ImportRun.Trigger.MANUAL,
    waiting: int = 0,
) -> ImportRun:
    """`start` for a file that is already planned (a scheduled run has no actor).

    Refused with a conflict while another run of the source is going.
    """
    _claim(source)
    missing = [asdict(m) for m in planned.missing]
    if planned.brake.tripped:
        return _stopped(actor, source, planned, len(set(codes)), trigger=trigger)
    by_code = {item.code: item for item in planned.items}
    ticked = list(dict.fromkeys(codes))
    results = []
    payload = []
    for code in ticked:
        item = by_code.get(code)
        if item is None:
            results.append(_result(code, "", "skipped", "Kod dosyada yok."))
        elif item.status in (xml_import.NEW, xml_import.LINKED, xml_import.UPDATE):
            payload.append(asdict(item))
        else:
            reason = " ".join(item.reasons) or "Alınamaz."
            results.append(_result(code, item.title, "skipped", reason))
    run = ImportRun.objects.create(
        source=source,
        created_by=actor,
        trigger=trigger,
        waiting=waiting,
        payload=payload,
        total=len(ticked),
        done=len(results),
        results=results,
        missing=missing,
    )
    transaction.on_commit(lambda: _enqueue(run.pk))
    return run


def _stopped(
    actor: User | None,
    source: ImportSource,
    planned: xml_import.Plan,
    ticked: int,
    *,
    trigger: str,
) -> ImportRun:
    run = ImportRun.objects.create(
        source=source,
        created_by=actor,
        trigger=trigger,
        status=ImportRun.Status.STOPPED,
        total=ticked,
        stopped_reasons=planned.brake.reasons,
        missing=[asdict(m) for m in planned.missing],
        finished_at=timezone.now(),
    )
    before = previous_scheduled(run)
    if before is None or before.status != ImportRun.Status.STOPPED:
        audit.record(
            actor,
            audit.Action.CATALOGUE_IMPORT,
            target=("catalogue_import", source.name),
            summary=f"XML içe aktarma durduruldu: {source.name}",
            after={"source": source.name, "reasons": planned.brake.reasons},
        )
    return run


def previous_scheduled(run: ImportRun) -> ImportRun | None:
    """The scheduled run before a scheduled `run`; None for a run made by hand.

    A schedule can fetch every few minutes, so a problem is logged when it starts, not
    on every retry. What a person starts is always logged.
    """
    if run.trigger != ImportRun.Trigger.SCHEDULED:
        return None
    earlier = ImportRun.objects.filter(
        source_id=run.source_id,
        trigger=ImportRun.Trigger.SCHEDULED,
        pk__lt=run.pk,
    )
    return earlier.order_by("-pk").first()


def _worth_logging(run: ImportRun, counts: dict[str, int]) -> bool:
    """Whether a finished run goes in the Audit log."""
    if run.trigger != ImportRun.Trigger.SCHEDULED or any(map(counts.get, CHANGES)):
        return True
    if not counts.get("failed"):
        return False
    before = previous_scheduled(run)
    return before is None or all(r["outcome"] != "failed" for r in before.results)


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
    return {
        "code": code,
        "title": title,
        "outcome": outcome,
        "reason": reason,
        "photos": 0,  # stored so far
        "photo_problems": [],
        "updated": [],  # what an update changed
    }


def process_chunk(run_id: int) -> bool:
    """Do the next piece of a run: a batch of items, else a batch of photos.

    True when more remains (the caller queues another chunk).
    """
    with transaction.atomic():
        run = ImportRun.objects.select_for_update().get(pk=run_id)
        if run.status == ImportRun.Status.DONE:
            return False
        run.status = ImportRun.Status.RUNNING
        deadline = time.monotonic() + BUDGET_SECONDS
        offset = run.done - (run.total - len(run.payload))  # items already created
        batch = run.payload[offset : offset + CHUNK]
        for item in batch:
            result, jobs = _apply_item(run, item)
            run.results.append(result)
            run.photo_jobs.extend(jobs)
            run.done += 1
            if time.monotonic() > deadline:
                break
        if not batch:
            _download_photos(run, deadline)
        more = run.done < run.total or run.photo_offset < len(run.photo_jobs)
        if not more:
            _finish(run)
        run.save()
    return more


def _finish(run: ImportRun) -> None:
    run.status = ImportRun.Status.DONE
    run.payload = []
    run.photo_jobs = []
    run.finished_at = timezone.now()
    counts: dict[str, int] = {}
    for result in run.results:
        counts[result["outcome"]] = counts.get(result["outcome"], 0) + 1
    if not _worth_logging(run, counts):
        return
    audit.record(
        run.created_by,
        audit.Action.CATALOGUE_IMPORT,
        target=("catalogue_import", run.source.name),
        summary=(
            f"XML içe aktarma: {run.source.name} "
            f"({counts.get('created', 0)} yeni, "
            f"{counts.get('updated', 0)} güncellenen, "
            f"{counts.get('linked', 0)} bağlanan, "
            f"{counts.get('skipped', 0) + counts.get('failed', 0)} alınmayan ürün)"
        ),
        after={"source": run.source.name, **counts},
    )


def _apply_item(run: ImportRun, item: dict) -> tuple[dict, list[dict]]:
    """The item's result, and the photo jobs of a Product that was created."""
    try:
        with transaction.atomic():
            outcome, jobs = _create(run, item)
    except (ApiError, IntegrityError) as error:
        failed = _result(item["code"], item["title"], "failed", _reason(error))
        return failed, []
    except Exception:
        logger.exception("XML import: item %s failed", item["code"])
        failed = _result(item["code"], item["title"], "failed", "Beklenmeyen bir hata.")
        return failed, []
    result = _result(item["code"], item["title"], outcome)
    if outcome == "updated":
        result["updated"] = [_label(c) for c in item["changes"]]
    return result, jobs


def _label(change: dict) -> str:
    return (
        f"{change['label']} ({change['variant']})"
        if change["variant"]
        else change["label"]
    )


def _download_photos(run: ImportRun, deadline: float) -> None:
    """Fetch the next photos of created Products; a failed one is listed, not fatal."""
    results = {r["code"]: r for r in run.results}
    taken = 0
    while (
        run.photo_offset < len(run.photo_jobs)
        and taken < PHOTO_CHUNK
        and time.monotonic() < deadline
    ):
        job = run.photo_jobs[run.photo_offset]
        problem = _store_photo(run, job)
        result = results[job["code"]]
        if problem is None:
            result["photos"] += 1
        else:
            result["photo_problems"].append(f"{job['url']}: {problem}")
        run.photo_offset += 1
        taken += 1


def _store_photo(run: ImportRun, job: dict) -> str | None:
    """Download one photo into the Product by the usual upload; None, or the reason."""
    try:
        got = safe_fetch.fetch(
            job["url"],
            max_bytes=media.MAX_BYTES,
            allowed_types=PHOTO_TYPES,
            deadline=PHOTO_DEADLINE,
        )
        value = (
            OptionValue.objects.get(pk=job["option_value_id"])
            if job.get("option_value_id")
            else None
        )
        # A job queued before Options existed carries the old Colour tag.
        colour = (
            Colour.objects.get(pk=job["colour_id"]) if job.get("colour_id") else None
        )
        with transaction.atomic():
            product = Product.objects.get(pk=job["product_id"])
            media.upload(
                run.created_by,
                product,
                io.BytesIO(got.data),
                colour=colour,
                option_value=value,
            )
    except safe_fetch.FetchError as error:
        return error.message
    except ApiError as error:
        return _reason(error)
    except Exception:
        logger.exception("XML import: photo %s failed", job["url"])
        return "Beklenmeyen bir hata."
    return None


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


def _create(run: ImportRun, item: dict) -> tuple[str, list[dict]]:
    """Create or link the item; also the photo jobs for a Product that was created."""
    source = run.source
    if item["status"] == xml_import.UPDATE:
        return _update(run, item), []
    if item["status"] == xml_import.LINKED:
        return _link(source, item), []
    product = catalog.create_product(
        title=item["title"],
        product_class=ProductClass.objects.get(pk=item["product_class_id"]),
        category=Category.objects.get(pk=item["category_id"]),
        shelf_price=Decimal(item["price"]),
        cost_price=Decimal(item["file_price"]),
        brand=_brand(item["brand"]),
        description=item["description"],
        gender=item["gender"] or None,
        age_group=item["age_group"] or None,
    )
    ImportedItem.objects.create(source=source, code=item["code"], product=product)
    jobs = [_job(item, product, url, None) for url in item["photos"]]
    for planned in item["variants"]:
        jobs.extend(
            _job(item, product, url, planned["photo_value_id"])
            for url in planned["photos"]
        )
        variant = _new_variant(run, product, planned)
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
    return "created", jobs


def _new_variant(run: ImportRun, product: Product, planned: dict) -> Product:
    """The Variant for one planned combination of Option values. A class with no
    Options already has its one Variant, made with the Product: fill that in."""
    override = Decimal(planned["price"]) if planned["price"] else None
    if catalog.has_no_options(product.product_class):
        made = VariantProfile.objects.filter(parent=product).first()
        if made is not None:
            return catalog.update_variant(
                run.created_by,
                made.product,
                barcode=planned["barcode"],
                price_override=override,
            )
    return catalog.create_variant_from_values(
        product,
        value_ids=planned["value_ids"],
        barcode=planned["barcode"],
        price_override=override,
    )


def _job(item: dict, product: Product, url: str, option_value_id: int | None) -> dict:
    return {
        "code": item["code"],
        "product_id": product.pk,
        "url": url,
        "option_value_id": option_value_id,
    }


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


_PLAIN = {"cost_price": "cost_price", "price": "shelf_price"}


def _update(run: ImportRun, item: dict) -> str:
    """Write a known item's planned changes: Product fields, then each variant's stock.

    A published Product is updated like any other and keeps its status. Prices go
    through `update_product`, so a price change is audited like one made by hand.
    """
    changes: dict[str, object] = {}
    for change in item["changes"]:
        name, new = change["field"], change["new"]
        if name in _PLAIN:
            changes[_PLAIN[name]] = Decimal(new)
        elif name == "brand":
            changes["brand"] = _brand(new)
        elif name != "stock":
            changes[name] = new
    if changes:
        product = Product.objects.get(pk=item["product_id"])
        catalog.update_product(run.created_by, product, **changes)
    for change in item["changes"]:
        if change["field"] == "stock":
            _set_stock(run, change["variant"], int(change["new"]))
    return "updated"


def _set_stock(run: ImportRun, code: str, wanted: int) -> None:
    """Put the file's number on the shelf, whatever the shop has now."""
    link = ImportedVariant.objects.select_related("variant").get(
        source=run.source,
        code=code,
    )
    variant = link.variant
    delta = wanted - stock.records_for([variant.pk])[variant.pk].num_in_stock
    if delta:
        stock.adjust(
            run.created_by,
            variant,
            delta=delta,
            reason=f"XML içe aktarma: {run.source.name}",
        )
