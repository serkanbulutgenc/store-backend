# ruff: noqa: TC002, TC003
"""Owner-only XML Import sources: look into a file, then save how it maps."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from decimal import Decimal

from django.shortcuts import get_object_or_404
from ninja import File
from ninja import Form
from ninja import Router
from ninja import Schema
from ninja.files import UploadedFile
from pydantic import Field

from store_backend.api.permissions import requires
from store_backend.catalog.models import ImportRun
from store_backend.catalog.models import ImportSource
from store_backend.services import import_sources
from store_backend.services import xml_import
from store_backend.services import xml_import_apply
from store_backend.services import xml_inspect
from store_backend.staff.permissions import Perm

router = Router(tags=["catalog"])


class XmlElementOut(Schema):
    path: str
    count: int


class XmlFieldOut(Schema):
    path: str  # relative to its element: title, images/image, @id, price/@currency
    samples: list[str]
    repeated: bool  # more than once inside one element


class XmlInspectionOut(Schema):
    elements: list[XmlElementOut]
    item_count: int | None
    fields: list[XmlFieldOut]
    variant_count: int | None
    variant_fields: list[XmlFieldOut]


class InspectIn(Schema):
    item_path: str | None = None
    variant_path: str | None = None


@router.post(
    "/import-sources/inspect",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_inspect_xml",
    response=XmlInspectionOut,
)
def inspect_xml(request, file: File[UploadedFile], options: Form[InspectIn]):
    """The elements of an XML file and, for the chosen product and variant element,
    their fields with sample values. Nothing is stored or imported."""
    return xml_inspect.inspect(
        file.read(xml_inspect.MAX_BYTES + 1),
        item_path=options.item_path or None,
        variant_path=options.variant_path or None,
    )


class StoreFieldOut(Schema):
    key: str
    label: str
    level: str
    required_for: list[str]  # the shapes (nested, flat) that must map it
    multiple: bool


class CategoryMatch(Schema):
    category: int
    product_class: int | None = None  # None: the source's default class


class ImportSourceIn(Schema):
    name: str
    shape: str
    item_path: str
    variant_path: str = ""
    group_field: str = ""
    mapping: dict[str, str] = Field(default_factory=dict)
    default_product_class: int | None = None
    category_matches: dict[str, CategoryMatch] = Field(default_factory=dict)
    option_matches: dict[str, dict[str, int]] = Field(default_factory=dict)
    stock_mode: str = "theirs"
    price_markup: Decimal | None = None
    price_round: int = 1
    overwrite: list[str] | None = None  # None: the defaults
    url: str = ""
    fetch_every_minutes: int | None = None


class ImportSourcePatch(Schema):
    name: str | None = None
    shape: str | None = None
    item_path: str | None = None
    variant_path: str | None = None
    group_field: str | None = None
    mapping: dict[str, str] | None = None
    default_product_class: int | None = None
    category_matches: dict[str, CategoryMatch] | None = None
    option_matches: dict[str, dict[str, int]] | None = None
    stock_mode: str | None = None
    price_markup: Decimal | None = None
    price_round: int | None = None
    overwrite: list[str] | None = None
    url: str | None = None
    fetch_every_minutes: int | None = None


class RunSummaryOut(Schema):
    """One run without its item list: how it started, how it ended, what waits."""

    id: int
    status: str  # queued, running, done, failed or stopped
    trigger: str  # manual or scheduled
    waiting: int
    reasons: list[str] = Field(alias="stopped_reasons")  # stopped or failed: why
    counts: dict[str, int]
    created_at: datetime
    finished_at: datetime | None

    @staticmethod
    def resolve_counts(obj) -> dict[str, int]:
        return import_sources.run_counts(obj)


class ImportSourceOut(Schema):
    id: int
    name: str
    shape: str
    item_path: str
    variant_path: str
    group_field: str
    mapping: dict[str, str]
    default_product_class: int | None = Field(None, alias="default_product_class_id")
    category_matches: dict[str, CategoryMatch]
    option_matches: dict[str, dict[str, int]]  # Option id -> file value -> value id
    stock_mode: str
    price_markup: Decimal | None
    price_round: int
    overwrite: list[str]
    url: str  # private to the Owner: it carries its own token
    fetch_every_minutes: int | None
    last_scheduled_at: datetime | None
    last_scheduled_run: RunSummaryOut | None
    waiting_new: int  # new items the last scheduled fetch left for review
    linked_products: int  # Products this source brought in or linked
    updated_at: datetime

    @staticmethod
    def resolve_last_scheduled_run(obj):
        return import_sources.last_scheduled_run(obj)

    @staticmethod
    def resolve_linked_products(obj) -> int:
        return obj.imported_items.count()

    @staticmethod
    def resolve_waiting_new(obj) -> int:
        return import_sources.waiting_new(obj)


@router.get(
    "/import-sources/fields",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_import_source_fields",
    response=list[StoreFieldOut],
)
def import_source_fields(request):
    """The store fields a source can map, and which are required for each shape."""
    return [
        {**asdict(f), "required_for": list(f.required_for)}
        for f in import_sources.FIELDS
    ]


class OverwritableOut(Schema):
    key: str
    label: str
    default: bool


@router.get(
    "/import-sources/overwritable",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_import_source_overwritable",
    response=list[OverwritableOut],
)
def import_source_overwritable(request):
    """The fields a re-import can be allowed to overwrite, and the default ones."""
    return [asdict(o) for o in import_sources.OVERWRITABLE]


@router.get(
    "/import-sources",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_list_import_sources",
    response=list[ImportSourceOut],
)
def list_import_sources(request):
    return list(ImportSource.objects.all())


@router.post(
    "/import-sources",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_create_import_source",
    response={201: ImportSourceOut},
)
def create_import_source(request, data: ImportSourceIn):
    return 201, import_sources.create(data.model_dump())


@router.get(
    "/import-sources/{source_id}",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_get_import_source",
    response=ImportSourceOut,
)
def get_import_source(request, source_id: int):
    return get_object_or_404(ImportSource, pk=source_id)


@router.patch(
    "/import-sources/{source_id}",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_update_import_source",
    response=ImportSourceOut,
)
def update_import_source(request, source_id: int, data: ImportSourcePatch):
    source = get_object_or_404(ImportSource, pk=source_id)
    return import_sources.update(source, data.model_dump(exclude_unset=True))


@router.delete(
    "/import-sources/{source_id}",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_delete_import_source",
    response={204: None},
)
def delete_import_source(request, source_id: int):
    source = get_object_or_404(ImportSource, pk=source_id)
    xml_import_apply.delete_source(request.user, source)
    return 204, None


class PlannedVariantOut(Schema):
    code: str
    value_ids: list[int]
    options: list[str]  # the values' names, in the class's Option order
    barcode: str | None
    barcode_exists: bool
    file_stock: int | None
    stock_applies: bool
    price: str | None
    photos: list[str]


class PlannedChangeOut(Schema):
    field: str
    label: str
    old: str | None
    new: str | None
    variant: str | None  # the file's variant code, for a variant's stock


class PlannedItemOut(Schema):
    code: str
    title: str
    status: str  # new, linked, known or skipped
    reasons: list[str]
    category: str | None
    product_class: str | None
    price: str | None
    brand: str | None
    brand_is_new: bool
    description: str
    description_cut: bool
    photo_count: int
    variants: list[PlannedVariantOut]
    changes: list[PlannedChangeOut]
    new_variants: list[str]
    missing_variants: list[str]


class PreviewCounts(Schema):
    new: int
    linked: int
    update: int
    unchanged: int
    skipped: int


class MissingItemOut(Schema):
    code: str
    title: str


class BrakeOut(Schema):
    tripped: bool
    reasons: list[str]


class FileValueOut(Schema):
    value: str
    count: int
    matched: bool


class OptionFileValuesOut(Schema):
    option_id: int
    name: str
    values: list[FileValueOut]


class FileValuesOut(Schema):
    categories: list[FileValueOut]
    options: list[OptionFileValuesOut]  # one per Option the source maps a field to


class PreviewOut(Schema):
    counts: PreviewCounts
    values: FileValuesOut
    missing: list[MissingItemOut]
    brake: BrakeOut
    items: list[PlannedItemOut]


@router.post(
    "/import-sources/{source_id}/preview",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_preview_import",
    response=PreviewOut,
)
def preview_import(request, source_id: int, file: File[UploadedFile]):
    """What an import of this file would do. Writes nothing."""
    source = get_object_or_404(ImportSource, pk=source_id)
    return _preview(source, file.read(xml_inspect.MAX_BYTES + 1))


def _preview(source: ImportSource, raw: bytes) -> dict:
    planned = xml_import.plan(source, raw)
    return {
        "counts": planned.counts(),
        "values": {"categories": planned.categories, "options": planned.options},
        "missing": planned.missing,
        "brake": {"tripped": planned.brake.tripped, "reasons": planned.brake.reasons},
        "items": planned.items,
    }


@router.post(
    "/import-sources/{source_id}/fetch/preview",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_preview_import_fetch",
    response=PreviewOut,
)
def preview_import_fetch(request, source_id: int):
    """The preview of the file read from the source's address. Writes nothing."""
    source = get_object_or_404(ImportSource, pk=source_id)
    return _preview(source, import_sources.fetch_file(source))


class RunResultOut(Schema):
    code: str
    title: str
    outcome: str  # created, updated, linked, skipped or failed
    reason: str
    photos: int = 0  # photos stored
    updated: list[str] = Field(default_factory=list)  # what an update changed
    photo_problems: list[str] = Field(default_factory=list)


class ImportRunOut(Schema):
    id: int
    status: str  # queued, running, done, failed or stopped
    trigger: str  # manual or scheduled
    waiting: int  # new items a scheduled run left for review
    done: int
    total: int
    photos_done: int
    photos_total: int
    stopped_reasons: list[str]  # why the safety brake applied nothing
    missing: list[MissingItemOut]  # known items the file did not have
    results: list[RunResultOut]
    created_at: datetime
    finished_at: datetime | None


@router.post(
    "/import-sources/{source_id}/runs",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_start_import_run",
    response={202: ImportRunOut},
)
def start_import_run(
    request,
    source_id: int,
    file: File[UploadedFile],
    codes: Form[list[str] | None] = None,
):
    """Create the ticked items as drafts in the background; poll the run."""
    source = get_object_or_404(ImportSource, pk=source_id)
    raw = file.read(xml_inspect.MAX_BYTES + 1)
    return 202, xml_import_apply.start(request.user, source, raw, codes or [])


@router.post(
    "/import-sources/{source_id}/fetch/runs",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_start_import_run_fetch",
    response={202: ImportRunOut},
)
def start_import_run_fetch(
    request,
    source_id: int,
    codes: Form[list[str] | None] = None,
):
    """Read the file again from the source's address, then run it as an upload would.

    Nothing carries over from the preview: the file is fetched and planned afresh, and a
    failed fetch creates no run.
    """
    source = get_object_or_404(ImportSource, pk=source_id)
    raw = import_sources.fetch_file(source)
    return 202, xml_import_apply.start(request.user, source, raw, codes or [])


RUN_LIST = 20


@router.get(
    "/import-sources/{source_id}/runs",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_list_import_runs",
    response=list[RunSummaryOut],
)
def list_import_runs(request, source_id: int):
    """The source's latest runs, newest first, with how each ended."""
    source = get_object_or_404(ImportSource, pk=source_id)
    return list(source.runs.all()[:RUN_LIST])


@router.get(
    "/import-sources/{source_id}/runs/{run_id}",
    auth=requires(Perm.IMPORT_CATALOGUE),
    operation_id="catalog_get_import_run",
    response=ImportRunOut,
)
def get_import_run(request, source_id: int, run_id: int):
    return get_object_or_404(ImportRun, pk=run_id, source_id=source_id)
