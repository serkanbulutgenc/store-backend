"""A scheduled fetch of an Import source: read its address and re-import on its own.

It is "fetch now" with nobody at the screen, so it changes only what an Owner would
already have ticked: the updates the source's overwrite rules allow. New items are not
created; they are counted on the run (`waiting`) and stay for the Owner to review. The
safety brake stops a run the same way. A fetch that fails, or a file that cannot be
read, is recorded as a failed run with its reason and changes nothing. The address, and
the token it may carry, never reach the run, the audit log or a log line.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from django.utils import timezone

from store_backend.api.errors import ApiError
from store_backend.api.errors import ConflictError
from store_backend.catalog.models import ImportRun
from store_backend.catalog.models import ImportSource
from store_backend.services import audit
from store_backend.services import import_sources
from store_backend.services import xml_import
from store_backend.services import xml_import_apply

if TYPE_CHECKING:
    from datetime import datetime

logger = logging.getLogger(__name__)

KEEP_QUIET = 20  # scheduled runs without a change kept per source

SLACK = timedelta(minutes=2)  # a sweep may come a little early; under its 5 minutes


def run(source: ImportSource, now: datetime | None = None) -> ImportRun | None:
    """Fetch the source's file and apply its updates; always leaves a run to read.

    None when another run of the source is going, or another sweep took this turn:
    nothing is fetched, and a later sweep tries again.
    """
    if xml_import_apply.busy(source) or not _take_turn(source, now or timezone.now()):
        return None
    _prune(source)
    try:
        planned = xml_import.plan(source, import_sources.fetch_file(source))
    except ApiError as error:
        return _failed(source, error.message)
    except Exception:  # noqa: BLE001
        # not exc_info: a traceback could carry the address
        logger.error("Import source %s: a scheduled fetch failed", source.pk)  # noqa: TRY400
        return _failed(source, "Beklenmeyen bir hata.")
    updates = [i.code for i in planned.items if i.status == xml_import.UPDATE]
    waiting = sum(
        i.status in (xml_import.NEW, xml_import.LINKED) for i in planned.items
    )
    try:
        return xml_import_apply.start_planned(
            None,
            source,
            planned,
            updates,
            trigger=ImportRun.Trigger.SCHEDULED,
            waiting=waiting,
        )
    except ConflictError:  # a run began while this file was being fetched
        return None


def _take_turn(source: ImportSource, now: datetime) -> bool:
    """Mark the fetch as started, unless someone did since `source` was read."""
    taken = ImportSource.objects.filter(
        pk=source.pk,
        last_scheduled_at=source.last_scheduled_at,
    ).update(last_scheduled_at=now)
    source.last_scheduled_at = now
    return bool(taken)


def _failed(source: ImportSource, reason: str) -> ImportRun:
    failed = ImportRun.objects.create(
        source=source,
        trigger=ImportRun.Trigger.SCHEDULED,
        status=ImportRun.Status.FAILED,
        stopped_reasons=[reason],
        finished_at=timezone.now(),
    )
    before = xml_import_apply.previous_scheduled(failed)
    if before is None or before.status != ImportRun.Status.FAILED:
        audit.record(
            None,
            audit.Action.CATALOGUE_IMPORT,
            target=("catalogue_import", source.name),
            summary=f"XML otomatik getirme başarısız: {source.name}",
            after={"source": source.name, "reason": reason},
        )
    return failed


def _prune(source: ImportSource) -> None:
    """Drop old scheduled runs that changed nothing, leaving room for the next one."""
    quiet = source.runs.filter(trigger=ImportRun.Trigger.SCHEDULED).exclude(
        status__in=(ImportRun.Status.QUEUED, ImportRun.Status.RUNNING),
    )
    for outcome in xml_import_apply.CHANGES:
        quiet = quiet.exclude(results__contains=[{"outcome": outcome}])
    old = quiet.order_by("-pk").values_list("pk", flat=True)[KEEP_QUIET - 1 :]
    ImportRun.objects.filter(pk__in=list(old)).delete()


def _is_due(source: ImportSource, now: datetime) -> bool:
    last = source.last_scheduled_at
    period = timedelta(minutes=source.fetch_every_minutes)
    return last is None or now - last >= period - SLACK


def due(now: datetime | None = None) -> list[ImportSource]:
    """The sources whose scheduled fetch is due at `now`."""
    now = now or timezone.now()
    scheduled = ImportSource.objects.exclude(url="").exclude(fetch_every_minutes=None)
    return [s for s in scheduled.order_by("pk") if _is_due(s, now)]


def sweep(now: datetime | None = None) -> dict[str, int]:
    """Fetch every due source, one after the other; one failing never stops the rest."""
    now = now or timezone.now()
    counts = {"due": 0, "started": 0, "skipped": 0, "errors": 0}
    for source in due(now):
        counts["due"] += 1
        try:
            started = run(source, now)
        except Exception:  # noqa: BLE001
            # not exc_info: a traceback could carry the address
            logger.error("Import source %s: its scheduled fetch crashed", source.pk)  # noqa: TRY400
            counts["errors"] += 1
            continue
        counts["started" if started else "skipped"] += 1
    return counts
