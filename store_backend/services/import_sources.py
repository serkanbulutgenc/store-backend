# ruff: noqa: EM101, TRY003
"""XML Import sources (Owner only): validation of how a file maps to store fields.

A source is saved only when it is complete, so a later fetch can rely on it. The mapping
paths are the plain field paths `xml_inspect` shows: `title`, `images/image`, `@id`,
`price/@currency`, `g:price`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.db import transaction

from store_backend.api.errors import ConflictError
from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import ImportSource

NESTED = ImportSource.Shape.NESTED.value
FLAT = ImportSource.Shape.FLAT.value
BOTH = (NESTED, FLAT)
NAME_MAX = 100
PATH_MAX = 200
ELEMENT_PATH_MAX = 500  # the column's length


@dataclass(frozen=True)
class StoreField:
    key: str
    label: str
    level: str  # "product" or "variant"
    required_for: tuple[str, ...] = ()
    multiple: bool = False


FIELDS = (
    StoreField("product_code", "Ürün kodu", "product", (NESTED,)),
    StoreField("title", "Ürün adı", "product", BOTH),
    StoreField("category", "Kategori", "product", BOTH),
    StoreField("price", "Fiyat", "product", BOTH),
    StoreField("brand", "Marka", "product"),
    StoreField("description", "Açıklama", "product"),
    StoreField("photos", "Fotoğraflar", "product", multiple=True),
    StoreField("gender", "Cinsiyet", "product"),
    StoreField("age_group", "Yaş grubu", "product"),
    StoreField("variant_code", "Varyant kodu", "variant", BOTH),
    StoreField("colour", "Renk", "variant", BOTH),
    StoreField("size", "Beden", "variant", BOTH),
    StoreField("barcode", "Barkod", "variant"),
    StoreField("stock", "Stok", "variant"),
    StoreField("variant_price", "Varyant fiyatı", "variant"),
)
KEYS = {f.key: f for f in FIELDS}

_NAME = r"[^\W\d][\w.:-]*"  # an XML name: not starting with a digit, dot or hyphen
_FIELD_PATH = re.compile(rf"^(?:{_NAME}(?:/{_NAME})*(?:/@{_NAME})?|@{_NAME})$")
_ELEMENT_PATH = re.compile(rf"^(?:/{_NAME})+$")


def _bad(field: str, message: str) -> UnprocessableError:
    return UnprocessableError(message, fields={field: [message]})


def _element_path(field: str, value: str) -> str:
    value = value.strip()
    if len(value) > ELEMENT_PATH_MAX or not _ELEMENT_PATH.match(value):
        raise _bad(field, "Öğe yolu / ile başlamalı, örn. /catalog/products/product.")
    return value


def _field_path(key: str, value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > PATH_MAX or not _FIELD_PATH.match(text):
        label = KEYS[key].label
        raise _bad("mapping", f"{label} ({key}): geçerli bir alan yolu değil.")
    return text


def clean(data: dict) -> dict:
    """The values to save, or a 422 naming the field that is wrong."""
    name = str(data.get("name", "")).strip()
    if not name or len(name) > NAME_MAX:
        raise _bad("name", "Kaynak adı girin (en fazla 100 karakter).")
    shape = data.get("shape")
    if shape not in BOTH:
        raise _bad("shape", "Biçim iç içe ya da düz olmalı.")
    item = _element_path("item_path", str(data.get("item_path", "")))
    variant = str(data.get("variant_path") or "").strip()
    group = str(data.get("group_field") or "").strip()
    if shape == NESTED:
        if not variant or not variant.startswith(item + "/"):
            raise _bad("variant_path", "Varyant öğesi, ürün öğesinin içinde olmalı.")
        variant = _element_path("variant_path", variant)
        group = ""
    else:
        if variant:
            raise _bad(
                "variant_path",
                "Düz dosyada varyant öğesi olmaz; her satır bir varyanttır.",
            )
        group = _field_path("group_field", group)
        if not group:
            raise _bad("group_field", "Satırları ürünlere bağlayan alanı seçin.")
    return {
        "name": name,
        "shape": shape,
        "item_path": item,
        "variant_path": variant,
        "group_field": group,
        "mapping": _clean_mapping(data.get("mapping") or {}, shape),
    }


def _clean_mapping(raw: dict, shape: str) -> dict[str, str]:
    unknown = sorted(set(raw) - set(KEYS))
    if unknown:
        raise _bad("mapping", f"Bilinmeyen alan: {unknown[0]}")
    mapping = {}
    for key, value in raw.items():
        path = _field_path(key, value)
        if path:
            mapping[key] = path
    missing = [f for f in FIELDS if shape in f.required_for and f.key not in mapping]
    if missing:
        names = ", ".join(f"{f.label} ({f.key})" for f in missing)
        raise _bad("mapping", f"Zorunlu alan eşlenmedi: {names}")
    return mapping


def _check_name_free(name: str, *, ignore: int | None = None) -> None:
    taken = ImportSource.objects.filter(name__iexact=name)
    if ignore is not None:
        taken = taken.exclude(pk=ignore)
    if taken.exists():
        raise ConflictError("Bu ada sahip bir kaynak zaten var.", code="name_taken")


@transaction.atomic
def create(data: dict) -> ImportSource:
    values = clean(data)
    _check_name_free(values["name"])
    return ImportSource.objects.create(**values)


@transaction.atomic
def update(source: ImportSource, changes: dict) -> ImportSource:
    """Apply the changes to the saved source and check the whole result."""
    current = {
        "name": source.name,
        "shape": source.shape,
        "item_path": source.item_path,
        "variant_path": source.variant_path,
        "group_field": source.group_field,
        "mapping": source.mapping,
    }
    values = clean({**current, **changes})
    _check_name_free(values["name"], ignore=source.pk)
    for key, value in values.items():
        setattr(source, key, value)
    source.save()
    return source
