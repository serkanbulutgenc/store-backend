# ruff: noqa: TC002, TC003
"""Owner-only XML Import sources: look into a file, then save how it maps."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime

from django.shortcuts import get_object_or_404
from ninja import File
from ninja import Form
from ninja import Router
from ninja import Schema
from ninja.files import UploadedFile
from pydantic import Field

from store_backend.api.permissions import requires
from store_backend.catalog.models import ImportSource
from store_backend.services import import_sources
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


class ImportSourceIn(Schema):
    name: str
    shape: str
    item_path: str
    variant_path: str = ""
    group_field: str = ""
    mapping: dict[str, str] = Field(default_factory=dict)


class ImportSourcePatch(Schema):
    name: str | None = None
    shape: str | None = None
    item_path: str | None = None
    variant_path: str | None = None
    group_field: str | None = None
    mapping: dict[str, str] | None = None


class ImportSourceOut(Schema):
    id: int
    name: str
    shape: str
    item_path: str
    variant_path: str
    group_field: str
    mapping: dict[str, str]
    updated_at: datetime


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
    get_object_or_404(ImportSource, pk=source_id).delete()
    return 204, None
