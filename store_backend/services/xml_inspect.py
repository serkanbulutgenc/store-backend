# ruff: noqa: EM101, EM102, TRY003
"""Looking into an uploaded XML file so the Owner can map it (Owner only).

The file is read once, as a stream, with `defusedxml`: entity declarations and
external references are refused, so a "billion laughs" or `file://` file is a plain
error. Nothing is stored. `inspect` lists the elements that hold items, and for the
chosen item element (and the variant element inside it) every field with a few real
sample values.

A field is a path relative to its element: `title`, `images/image`, `@id` (an attribute
of the element itself) or `price/@currency`. A namespace keeps the file's own prefix:
`g:price`.
"""

from __future__ import annotations

import io
from collections import Counter
from dataclasses import dataclass
from dataclasses import field
from xml.etree.ElementTree import ParseError

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import iterparse

from store_backend.api.errors import UnprocessableError

MAX_BYTES = 20 * 1024 * 1024
MAX_ITEMS = 20_000  # of the chosen item (or variant) element
MAX_ELEMENTS = 2_000_000
MAX_DEPTH = 64
MAX_PATHS = 5_000  # distinct element paths
SAMPLES = 3
SAMPLE_LENGTH = 200


def _refuse(message: str) -> UnprocessableError:
    return UnprocessableError(message, fields={"file": [message]})


@dataclass
class _Field:
    samples: list[str] = field(default_factory=list)
    repeated: bool = False

    def add(self, text: str) -> None:
        sample = text[:SAMPLE_LENGTH]
        if sample not in self.samples and len(self.samples) < SAMPLES:
            self.samples.append(sample)


@dataclass
class _Group:
    """The fields found under one kind of element (items or variants)."""

    path: str
    count: int = 0
    fields: dict[str, _Field] = field(default_factory=dict)
    seen: Counter = field(default_factory=Counter)  # within the current element

    def start(self) -> None:
        self.count += 1
        if self.count > MAX_ITEMS:
            raise _refuse(f"Dosyada çok fazla kayıt var (en fazla {MAX_ITEMS}).")
        self.seen = Counter()

    def note(self, relative: str, text: str) -> None:
        entry = self.fields.setdefault(relative, _Field())
        self.seen[relative] += 1
        if text:
            entry.add(text)

    def finish(self) -> None:
        for relative, times in self.seen.items():
            if times > 1:
                self.fields[relative].repeated = True

    def out(self) -> list[dict]:
        return [
            {"path": p, "samples": f.samples, "repeated": f.repeated}
            for p, f in self.fields.items()
            if f.samples
        ]


def _name_of(tag: str, prefixes: dict[str, str]) -> str:
    if not tag.startswith("{"):
        return tag
    uri, local = tag[1:].split("}", 1)
    prefix = prefixes.get(uri, "")
    return f"{prefix}:{local}" if prefix else local


def _relative(path: str, base: str, tail: str = "") -> str:
    inside = path[len(base) + 1 :] if path != base else ""
    return "/".join(part for part in (inside, tail) if part)


def inspect(
    raw: bytes,
    item_path: str | None = None,
    variant_path: str | None = None,
) -> dict:
    """The file's item elements, and the fields of the chosen item and variant."""
    if len(raw) > MAX_BYTES:
        raise _refuse(
            f"Dosya büyük: en fazla {MAX_BYTES // (1024 * 1024)} MB olabilir.",
        )
    if variant_path and not (item_path and variant_path.startswith(item_path + "/")):
        raise _refuse("Varyant öğesi, ürün öğesinin içinde olmalı.")
    items = _Group(item_path) if item_path else None
    variants = _Group(variant_path) if variant_path else None
    counts: Counter = Counter()
    has_children: set[str] = set()
    try:
        _read(raw, items, variants, counts, has_children)
    except DefusedXmlException:
        msg = (
            "Dosya güvenli olmayan XML içeriyor (varlık tanımı veya dış kaynak); "
            "kabul edilmedi."
        )
        raise _refuse(msg) from None
    except ParseError as error:
        raise _refuse(f"XML okunamadı: {error}") from None
    for group, what in ((items, "Ürün"), (variants, "Varyant")):
        if group is not None and group.count == 0:
            raise _refuse(f"{what} öğesi dosyada yok: {group.path}")
    return {
        "elements": [
            {"path": p, "count": n}
            for p, n in counts.items()
            if p in has_children and p.count("/") > 1
        ],
        "item_count": items.count if items else None,
        "fields": items.out() if items else [],
        "variant_count": variants.count if variants else None,
        "variant_fields": variants.out() if variants else [],
    }


def _read(  # noqa: C901, PLR0912
    raw: bytes,
    items: _Group | None,
    variants: _Group | None,
    counts: Counter,
    has_children: set[str],
) -> None:
    prefixes: dict[str, str] = {}
    stack: list[str] = []
    total = 0
    in_item = in_variant = False
    stream = iterparse(
        io.BytesIO(raw),
        events=("start-ns", "start", "end"),
        forbid_dtd=False,
        forbid_entities=True,
        forbid_external=True,
    )
    for event, value in stream:
        if event == "start-ns":
            prefix, uri = value
            prefixes.setdefault(uri, prefix)
            continue
        elem = value
        if event == "start":
            stack.append(_name_of(elem.tag, prefixes))
            total += 1
            path = "/" + "/".join(stack)
            if total > MAX_ELEMENTS or len(stack) > MAX_DEPTH:
                raise _refuse("Dosya çok karmaşık: öğe sayısı veya iç içe düzey fazla.")
            counts[path] += 1
            if len(counts) > MAX_PATHS:
                raise _refuse("Dosyada çok fazla farklı öğe adı var.")
            if len(stack) > 1:
                has_children.add("/" + "/".join(stack[:-1]))
            if items is not None and path == items.path:
                items.start()
                in_item = True
            if variants is not None and path == variants.path:
                variants.start()
                in_variant = True
            continue
        path = "/" + "/".join(stack)
        text = (elem.text or "").strip()
        owner = variants if in_variant else items if in_item else None
        if owner is not None:
            if text:
                owner.note(_relative(path, owner.path), text)
            for key, attr in elem.attrib.items():
                tail = "@" + _name_of(key, prefixes)
                if attr.strip():
                    owner.note(_relative(path, owner.path, tail), attr.strip())
        if variants is not None and path == variants.path:
            variants.finish()
            in_variant = False
        if items is not None and path == items.path:
            items.finish()
            in_item = False
        stack.pop()
        elem.clear()
