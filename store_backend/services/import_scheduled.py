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

DAILY_HOUR = 4  # a daily source runs at the first sweep from this hour (shop time)
HOURLY_GAP = timedelta(minutes=50)  # the sweep runs hourly; this leaves it some slack


def run(source: ImportSource) -> ImportRun | None:
    """Fetch the source's file and apply its updates; always leaves a run to read.

    None when another run of the source is going: nothing is fetched, and the next
    sweep tries again.
    """
    if xml_import_apply.busy(source):
        return None
    source.last_scheduled_at = timezone.now()
    source.save(update_fields=["last_scheduled_at"])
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


def _failed(source: ImportSource, reason: str) -> ImportRun:
    failed = ImportRun.objects.create(
        source=source,
        trigger=ImportRun.Trigger.SCHEDULED,
        status=ImportRun.Status.FAILED,
        stopped_reasons=[reason],
        finished_at=timezone.now(),
    )
    audit.record(
        None,
        audit.Action.CATALOGUE_IMPORT,
        target=("catalogue_import", source.name),
        summary=f"XML otomatik getirme başarısız: {source.name}",
        after={"source": source.name, "reason": reason},
    )
    return failed


def _is_due(source: ImportSource, now: datetime) -> bool:
    last = source.last_scheduled_at
    if source.fetch_schedule == ImportSource.Schedule.HOURLY:
        return last is None or now - last >= HOURLY_GAP
    if source.fetch_schedule == ImportSource.Schedule.DAILY:
        today = timezone.localtime(now)
        if today.hour < DAILY_HOUR:
            return False
        # Once per shop day, so a day that was skipped (a run going) is tried again at
        # the next sweep, and the time of day does not drift.
        return last is None or timezone.localtime(last).date() < today.date()
    return False


def due(now: datetime | None = None) -> list[ImportSource]:
    """The sources whose scheduled fetch is due at `now`."""
    now = now or timezone.now()
    scheduled = ImportSource.objects.exclude(url="").exclude(
        fetch_schedule=ImportSource.Schedule.OFF,
    )
    return [s for s in scheduled.order_by("pk") if _is_due(s, now)]


def sweep(now: datetime | None = None) -> dict[str, int]:
    """Fetch every due source, one after the other; one failing never stops the rest."""
    counts = {"due": 0, "started": 0, "skipped": 0, "errors": 0}
    for source in due(now):
        counts["due"] += 1
        try:
            started = run(source)
        except Exception:  # noqa: BLE001
            # not exc_info: a traceback could carry the address
            logger.error("Import source %s: its scheduled fetch crashed", source.pk)  # noqa: TRY400
            counts["errors"] += 1
            continue
        counts["started" if started else "skipped"] += 1
    return counts
