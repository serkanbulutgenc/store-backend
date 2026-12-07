# ruff: noqa: EM101, EM102, TRY003
"""Reading an uploaded XML file's items through an Import source's mapping.

`read` parses the file once as a stream with `defusedxml` (the same safety rules and
limits as `xml_inspect`) and returns each product with its mapped values and its
variants. Values are lists of text because a field may repeat (`images/image`).

A nested file has the product element with the variant element inside; product fields
are read outside the variant element. A flat file has one row per Variant: rows with
the same value in the group field make one product, whose product fields come from its
first row.
"""

from __future__ import annotations

import io
from collections import defaultdict
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from xml.etree.ElementTree import ParseError

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import iterparse

from store_backend.services import import_sources
from store_backend.services.xml_inspect import MAX_BYTES
from store_backend.services.xml_inspect import MAX_DEPTH
from store_backend.services.xml_inspect import MAX_ELEMENTS
from store_backend.services.xml_inspect import MAX_ITEMS
from store_backend.services.xml_inspect import _name_of
from store_backend.services.xml_inspect import _refuse
from store_backend.services.xml_inspect import _relative

if TYPE_CHECKING:
    from store_backend.catalog.models import ImportSource

Values = dict[str, list[str]]


@dataclass
class RawItem:
    """One product of the file: its mapped values and its variants' mapped values."""

    code: str | None  # the file's own product code (nested) or group value (flat)
    product: Values = field(default_factory=dict)
    variants: list[Values] = field(default_factory=list)


def _mapped(source: ImportSource, level: str, found: Values) -> Values:
    """The store fields of one level, read from the paths collected for an element."""
    out: Values = {}
    for key, path in source.mapping.items():
        if import_sources.KEYS[key].level == level and found.get(path):
            out[key] = found[path]
    return out


def _first(values: list[str] | None) -> str | None:
    return values[0] if values else None


def read(raw: bytes, source: ImportSource) -> list[RawItem]:
    if len(raw) > MAX_BYTES:
        raise _refuse(
            f"Dosya büyük: en fazla {MAX_BYTES // (1024 * 1024)} MB olabilir.",
        )
    try:
        return _read(raw, source)
    except DefusedXmlException:
        msg = (
            "Dosya güvenli olmayan XML içeriyor (varlık tanımı veya dış kaynak); "
            "kabul edilmedi."
        )
        raise _refuse(msg) from None
    except ParseError as error:
        raise _refuse(f"XML okunamadı: {error}") from None


def _read(raw: bytes, source: ImportSource) -> list[RawItem]:  # noqa: C901, PLR0912, PLR0915
    flat = source.shape == "flat"
    item_path = source.item_path
    variant_path = item_path if flat else source.variant_path
    prefixes: dict[str, str] = {}
    stack: list[str] = []
    total = rows = 0
    item_found: Values | None = None  # collected under the open product element
    variant_found: Values | None = None  # collected under the open variant element
    items: list[RawItem] = []
    by_group: dict[str, RawItem] = {}
    stream = iterparse(
        io.BytesIO(raw),
        events=("start-ns", "start", "end"),
        forbid_dtd=False,
        forbid_entities=True,
        forbid_external=True,
    )
    for event, elem in stream:
        if event == "start-ns":
            prefix, uri = elem
            prefixes.setdefault(uri, prefix)
            continue
        if event == "start":
            stack.append(_name_of(elem.tag, prefixes))
            total += 1
            if total > MAX_ELEMENTS or len(stack) > MAX_DEPTH:
                raise _refuse("Dosya çok karmaşık: öğe sayısı veya iç içe düzey fazla.")
            path = "/" + "/".join(stack)
            if path == item_path:
                item_found = defaultdict(list)
                if not flat:
                    items.append(RawItem(None))
            if path == variant_path:
                rows += 1
                if rows > MAX_ITEMS:
                    raise _refuse(
                        f"Dosyada çok fazla kayıt var (en fazla {MAX_ITEMS}).",
                    )
                variant_found = defaultdict(list)
            continue
        path = "/" + "/".join(stack)
        text = (elem.text or "").strip()
        in_variant = variant_found is not None
        if item_found is not None or in_variant:
            if in_variant and not flat:
                base = variant_path
                collect = variant_found
            else:
                base = item_path
                collect = item_found
            if flat:
                collect = item_found  # a row is both the product and the variant
            if text:
                collect[_relative(path, base)].append(text)
            for key, attr in elem.attrib.items():
                value = attr.strip()
                if value:
                    tail = "@" + _name_of(key, prefixes)
                    collect[_relative(path, base, tail)].append(value)
        if variant_found is not None and path == variant_path and not flat:
            items[-1].variants.append(_mapped(source, "variant", variant_found))
            variant_found = None
        if item_found is not None and path == item_path:
            if flat:
                _add_row(source, item_found, items, by_group)
            else:
                items[-1].product = _mapped(source, "product", item_found)
                items[-1].code = _first(items[-1].product.get("product_code"))
            item_found = variant_found = None
        stack.pop()
        elem.clear()
    return items


def _add_row(
    source: ImportSource,
    found: Values,
    items: list[RawItem],
    by_group: dict[str, RawItem],
) -> None:
    group = _first(found.get(source.group_field))
    if group is None:
        return  # a row with no group value cannot be tied to a product
    item = by_group.get(group)
    if item is None:
        item = by_group[group] = RawItem(group, _mapped(source, "product", found))
        items.append(item)
    item.variants.append(_mapped(source, "variant", found))
