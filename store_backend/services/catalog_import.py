# ruff: noqa: EM101, TRY003
"""Bulk catalogue import from one CSV file (Owner only).

`preview` plans the file against the current catalogue and writes nothing. `run`
plans the same file again and applies it in one transaction: any row error, or any
failure while applying, leaves the catalogue untouched. Rows with the same product
name and category become Variants of one Product; a Variant matches an existing one
by `sku` when given, else by Product + its Option values. Re-uploading a corrected file
updates price and stock instead of duplicating.

Columns (header names are case-insensitive; `,` `;` or tab separated, UTF-8):

    product_name*, category*, product_class*, <one column per Option>*,
    shelf_price_try*, quantity*, brand, sku, kdv_class, description, notes

There is one column per Option of the row's Product class, headed by the Option's name
(`Renk`, `Beden`; case-insensitive), holding the name of one of its values. A class
with no Options needs none. A column for an Option the row's class does not have is
ignored, so one file may mix classes.

`quantity` is the on-hand count to end up with; the difference goes through
`stock.adjust`, so it is audited. `kdv_class` is empty for the Product class default
or a percentage (0-100) overriding it. `category` is `Name` or a path such as
`Parent > Child > Grandchild`, up to five levels. `description` is the Product's
Markdown Description (at most 5000 characters; a Product's rows that fill it in must
agree). A blank or missing description never clears an existing one: edit it in the
Dashboard instead. `fit_note` is the Product's one-line Fit note (at most 120
characters, rows of one Product must agree); empty or missing leaves it as it is. Size
guides are not importable: a `size_guide` column is ignored. `notes` is ignored, and so
is the `supplier` column of older files. Brands and categories that do not exist (every
missing ancestor too) are created on confirm; Option values are never created (a colour
needs a swatch; add them on the Options screen) and an inactive one is refused. Products
are created as drafts.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from dataclasses import field
from decimal import Decimal
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models.functions import Lower
from oscar.apps.catalogue.models import Category
from oscar.apps.catalogue.models import Product
from oscar.apps.catalogue.models import ProductClass

from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import Brand
from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import VariantProfile
from store_backend.services import audit
from store_backend.services import catalog
from store_backend.services import size_guides
from store_backend.services import stock

if TYPE_CHECKING:
    from oscar.apps.partner.models import StockRecord

    from store_backend.users.models import User

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
REQUIRED = (
    "product_name",
    "category",
    "product_class",
    "shelf_price_try",
    "quantity",
)
OPTIONAL = ("brand", "sku", "kdv_class", "description", "fit_note", "notes")
MAX_KDV = Decimal(100)
MAX_ERRORS_SHOWN = 20
MAX_IMPORT_CATEGORY_DEPTH = catalog.MAX_CATEGORY_DEPTH


@dataclass
class RowError:
    row: int
    column: str
    message: str


@dataclass
class Line:
    row: int
    name: str
    category: tuple[str, ...]
    pclass: ProductClass
    values: tuple[OptionValue, ...]  # one per Option of the class, in its order
    price: Decimal
    quantity: int
    brand: str
    sku: str
    kdv: Decimal | None
    column: str  # where a repeated combination is reported: the last Option's column
    description: str | None = None  # None: the file has no description column
    fit_note: str = ""  # empty: leave the Product's Fit note as it is
    variant: VariantProfile | None = None  # the matched existing Variant
    action: str = "create"


@dataclass
class ProductPlan:
    key: tuple
    name: str
    category: tuple[str, ...]
    pclass: ProductClass
    price: Decimal
    kdv: Decimal | None
    brand: str
    description: str | None = None
    fit_note: str = ""
    product: Product | None = None  # the matched existing Product
    changed: bool = False  # an existing Product whose own fields the file would change
    lines: list[Line] = field(default_factory=list)


@dataclass
class Plan:
    products: list[ProductPlan] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    new_brands: list[str] = field(default_factory=list)
    new_categories: list[str] = field(default_factory=list)

    @property
    def lines(self) -> list[Line]:
        return sorted(
            (ln for p in self.products for ln in p.lines),
            key=lambda ln: ln.row,
        )

    def counts(self) -> dict[str, int]:
        return {
            "products_to_create": sum(1 for p in self.products if p.product is None),
            "products_to_update": sum(
                1 for p in self.products if p.product is not None
            ),
            "products_changed": sum(1 for p in self.products if p.changed),
            "variants_to_create": sum(1 for ln in self.lines if ln.action == "create"),
            "variants_to_update": sum(1 for ln in self.lines if ln.action == "update"),
            "variants_unchanged": sum(
                1 for ln in self.lines if ln.action == "unchanged"
            ),
        }


def _key(text: str) -> str:
    return " ".join(text.split()).casefold()


# --- reading the file ------------------------------------------------------------


def _read(raw: bytes) -> tuple[list[tuple[int, dict[str, str]]], list[RowError]]:
    if len(raw) > MAX_BYTES:
        raise UnprocessableError(
            "Dosya çok büyük (en fazla 2 MB).",
            fields={"file": ["Dosya çok büyük (en fazla 2 MB)."]},
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        msg = "Dosya UTF-8 olarak kaydedilmeli."
        raise UnprocessableError(msg, fields={"file": [msg]}) from None
    header_line = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=header_line.count)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = [_key(h).replace(" ", "_") for h in next(reader)]
    except StopIteration:
        msg = "Dosya boş."
        raise UnprocessableError(msg, fields={"file": [msg]}) from None
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        msg = f"Eksik sütun: {', '.join(missing)}."
        raise UnprocessableError(msg, fields={"file": [msg]})
    rows: list[tuple[int, dict[str, str]]] = []
    errors: list[RowError] = []
    try:
        for number, cells in enumerate(reader, start=2):
            if not any(c.strip() for c in cells):
                continue
            if len(rows) >= MAX_ROWS:
                msg = f"En fazla {MAX_ROWS} satır yüklenebilir."
                raise UnprocessableError(msg, fields={"file": [msg]})
            if len(cells) > len(header):
                errors.append(RowError(number, "", "Satırda fazladan sütun var."))
                continue
            values = dict.fromkeys(header, "")
            values.update(zip(header, (c.strip() for c in cells), strict=False))
            rows.append((number, values))
    except csv.Error:
        msg = "Dosya geçerli bir CSV değil."
        raise UnprocessableError(msg, fields={"file": [msg]}) from None
    return rows, errors


NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
MAX_AMOUNT = Decimal(1_000_000)
MAX_QUANTITY = 1_000_000


def _decimal(text: str) -> Decimal | None:
    """`199.90`, `199,90`, `1.299,90` or `1,299.90`, at most two decimals.
    Ambiguous (`1.299`) or non-numeric text (`nan`, `1e9`) is None, not a guess."""
    cleaned = text.replace("₺", "").replace("TL", "").replace(" ", "")
    if not NUMBER_RE.fullmatch(cleaned):
        return None
    marks = [c for c in cleaned if c in ".,"]
    whole, frac = cleaned, ""
    if marks:
        head, _, tail = cleaned.replace(",", ".").rpartition(".")
        thousands_only = len(marks) > 1 and len(set(marks)) == 1
        groups = re.split(r"[.,]", cleaned)
        if thousands_only and not all(len(g) == 3 for g in groups[1:]):  # noqa: PLR2004
            return None
        if len(tail) == 0 or (len(tail) == 3 and not thousands_only):  # noqa: PLR2004
            return None
        if not thousands_only:
            whole, frac = head, tail
    value = Decimal(f"{whole.replace('.', '').replace(',', '')}.{frac or '0'}")
    return value.quantize(Decimal("0.01")) if value <= MAX_AMOUNT else None


# --- lookups ---------------------------------------------------------------------


@dataclass
class _Catalogue:
    classes: dict[str, ProductClass]
    # per class id: its Options in order, each with its values by normalised name
    options: dict[int, list[tuple[str, dict[str, OptionValue]]]]
    brands: set[str]
    by_path: dict[tuple[str, ...], Category]

    @classmethod
    def load(cls) -> _Catalogue:
        categories = list(Category.objects.all().order_by("path"))
        keys: dict[str, tuple[str, ...]] = {}  # tree path -> normalised name path
        by_path: dict[tuple[str, ...], Category] = {}
        for c in categories:  # parents sort before their children
            key = (*keys.get(c.path[: -c.steplen], ()), _key(c.name))
            keys[c.path] = key
            by_path[key] = c
        values: dict[int, dict[str, OptionValue]] = {}
        for value in OptionValue.objects.all():
            values.setdefault(value.option_id, {})[_key(value.name)] = value
        options: dict[int, list[tuple[str, dict[str, OptionValue]]]] = {}
        picks = ClassOption.objects.select_related("option").order_by(
            "product_class_id",
            "position",
        )
        for pick in picks:
            options.setdefault(pick.product_class_id, []).append(
                (pick.option.name, values.get(pick.option_id, {})),
            )
        return cls(
            classes={
                _key(pc.name): pc
                for pc in ProductClass.objects.select_related("profile")
            },
            options=options,
            brands={_key(b.name) for b in Brand.objects.all()},
            by_path=by_path,
        )

    def category(self, path: tuple[str, ...]) -> Category | None:
        return self.by_path.get(tuple(_key(p) for p in path))


def _category_path(text: str) -> tuple[str, ...] | None:
    parts = tuple(" ".join(p.split()) for p in text.split(">"))
    if not 1 <= len(parts) <= MAX_IMPORT_CATEGORY_DEPTH or not all(parts):
        return None
    return parts


# --- planning --------------------------------------------------------------------


def _parse_line(  # noqa: C901, PLR0912
    number: int,
    values: dict[str, str],
    cat: _Catalogue,
    errors: list[RowError],
) -> Line | None:
    before = len(errors)

    def bad(column: str, message: str) -> None:
        errors.append(RowError(number, column, message))

    def get(column: str) -> str:
        return " ".join(values.get(column, "").split())

    name = get("product_name")
    if not name:
        bad("product_name", "Ürün adı girin.")
    path = _category_path(get("category"))
    if path is None:
        bad("category", "Kategori `Ad` veya `Üst > Alt` biçiminde olmalı.")
    pclass = cat.classes.get(_key(get("product_class")))
    if pclass is None:
        bad("product_class", "Bilinmeyen ürün sınıfı.")
    chosen: list[OptionValue] = []
    column = "product_class"
    for option_name, known in cat.options.get(pclass.pk, []) if pclass else []:
        column = _key(option_name).replace(" ", "_")
        if column not in values:
            bad(column, f"Eksik sütun: {option_name}.")
            continue
        value = known.get(_key(get(column)))
        if value is None:
            bad(
                column,
                f"Bilinmeyen {option_name} değeri; önce Seçenekler ekranından ekleyin.",
            )
        elif not value.is_active:
            bad(column, f"Bu {option_name} değeri kullanımda değil.")
        else:
            chosen.append(value)
    price = _decimal(get("shelf_price_try"))
    if price is None or price <= 0:
        bad("shelf_price_try", "Geçerli bir fiyat girin (en fazla 2 ondalık).")
    quantity_text = get("quantity")
    quantity = (
        int(quantity_text)
        if quantity_text.isascii()
        and quantity_text.isdecimal()
        and len(quantity_text) <= len(str(MAX_QUANTITY))
        else None
    )
    if quantity is None or quantity > MAX_QUANTITY:
        quantity = None
        bad("quantity", "Adet 0 veya daha büyük bir tam sayı olmalı.")
    kdv = None
    if get("kdv_class"):
        kdv = _decimal(get("kdv_class").rstrip("%"))
        if kdv is None or not 0 <= kdv <= MAX_KDV:
            bad("kdv_class", "KDV oranı boş veya 0 ile 100 arasında olmalı.")
    description = values.get("description")  # raw: Markdown keeps its line breaks
    if description is not None and len(description) > catalog.DESCRIPTION_MAX:
        bad(
            "description",
            f"Açıklama en fazla {catalog.DESCRIPTION_MAX} karakter olabilir.",
        )
    fit_note = get("fit_note")
    if len(fit_note) > size_guides.FIT_NOTE_MAX:
        bad(
            "fit_note",
            f"Kalıp notu en fazla {size_guides.FIT_NOTE_MAX} karakter olabilir.",
        )
    if len(errors) > before:
        return None
    return Line(
        row=number,
        name=name,
        category=path,  # type: ignore[arg-type]
        pclass=pclass,
        values=tuple(chosen),
        price=price,  # type: ignore[arg-type]
        quantity=quantity,  # type: ignore[arg-type]
        brand=get("brand"),
        sku=get("sku"),
        kdv=kdv,
        column=column,
        description=description,
        fit_note=fit_note,
    )


def _group(lines: list[Line], errors: list[RowError]) -> list[ProductPlan]:
    groups: dict[tuple, ProductPlan] = {}
    for ln in lines:
        key = (_key(ln.name), tuple(_key(p) for p in ln.category))
        plan = groups.get(key)
        if plan is None:
            plan = groups[key] = ProductPlan(
                key=key,
                name=ln.name,
                category=ln.category,
                pclass=ln.pclass,
                price=ln.price,
                kdv=ln.kdv,
                brand=ln.brand,
            )
        elif ln.pclass.pk != plan.pclass.pk:
            errors.append(
                RowError(
                    ln.row,
                    "product_class",
                    "Aynı ürünün satırlarında ürün sınıfı aynı olmalı.",
                ),
            )
            continue
        plan.brand = plan.brand or ln.brand
        if ln.description and ln.description.strip():
            if plan.description and plan.description != ln.description:
                errors.append(
                    RowError(
                        ln.row,
                        "description",
                        "Aynı ürünün satırlarında açıklama aynı olmalı.",
                    ),
                )
                continue
            plan.description = ln.description
        if ln.fit_note:
            if plan.fit_note and plan.fit_note != ln.fit_note:
                errors.append(
                    RowError(
                        ln.row,
                        "fit_note",
                        "Aynı ürünün satırlarında kalıp notu aynı olmalı.",
                    ),
                )
                continue
            plan.fit_note = ln.fit_note
        plan.lines.append(ln)
    for plan in groups.values():
        # The Product price is the most common line price (lowest on a tie), so row
        # order does not decide it.
        prices = [ln.price for ln in plan.lines]
        plan.price = min(prices, key=lambda x: (-prices.count(x), x))
    return list(groups.values())


def _match_products(
    plans: list[ProductPlan],
    cat: _Catalogue,
    errors: list[RowError],
) -> dict[int, dict[frozenset[int], VariantProfile]]:
    """Attach existing Products and Variants; returns variants by product pk."""
    names = {_key(p.name) for p in plans}
    existing: dict[tuple[str, int], Product] = {}
    candidates = (
        Product.objects.filter(structure=Product.PARENT)
        .annotate(lowered=Lower("title"))
        .filter(lowered__in=[n.lower() for n in names])
        .select_related("profile")
        .prefetch_related("categories")
    )
    for product in candidates:
        if _key(product.title) not in names:
            continue
        for category in product.categories.all():
            existing.setdefault((_key(product.title), category.pk), product)
    by_product: dict[int, dict[frozenset[int], VariantProfile]] = {}
    for plan in plans:
        category = cat.category(plan.category)
        if category is None:
            continue
        product = existing.get((_key(plan.name), category.pk))
        if product is None:
            continue
        if product.product_class_id != plan.pclass.pk:
            errors.extend(
                RowError(
                    ln.row,
                    "product_class",
                    "Mevcut ürünün sınıfı değiştirilemez.",
                )
                for ln in plan.lines
            )
            continue
        plan.product = product
        by_product[product.pk] = {}
    if by_product:
        existing_variants = VariantProfile.objects.filter(
            parent_id__in=by_product,
        ).prefetch_related("option_values")
        for vp in existing_variants:
            by_product[vp.parent_id][_slot_of(vp)] = vp
    return by_product


def _slot_of(vp: VariantProfile) -> frozenset[int]:
    """The Option values a Variant has: what tells it from its siblings."""
    return frozenset(ov.value_id for ov in vp.option_values.all())


def _match_variants(  # noqa: C901
    plans: list[ProductPlan],
    by_product: dict[int, dict[frozenset[int], VariantProfile]],
    errors: list[RowError],
) -> None:
    skus = {ln.sku for p in plans for ln in p.lines if ln.sku}
    by_sku = {
        vp.sku: vp
        for vp in VariantProfile.objects.filter(sku__in=skus).prefetch_related(
            "option_values",
        )
    }
    seen_sku: set[str] = set()
    for plan in plans:
        known = by_product.get(plan.product.pk, {}) if plan.product else {}
        seen: set[frozenset[int]] = set()
        for ln in plan.lines:
            slot = frozenset(v.pk for v in ln.values)
            if slot in seen:
                errors.append(
                    RowError(
                        ln.row,
                        ln.column,
                        "Bu seçenek değerleri dosyada tekrar ediyor."
                        if ln.values
                        else "Bu ürün sınıfının seçeneği yok; ürünün tek varyantı "
                        "olur. Seçenekleri Seçenekler ekranından seçin.",
                    ),
                )
                continue
            seen.add(slot)
            if ln.sku:
                if ln.sku in seen_sku:
                    errors.append(
                        RowError(ln.row, "sku", "Bu SKU dosyada tekrar ediyor."),
                    )
                    continue
                seen_sku.add(ln.sku)
            match = known.get(slot)
            by_given = by_sku.get(ln.sku) if ln.sku else None
            if by_given is not None:
                same = (
                    plan.product is not None and by_given.parent_id == plan.product.pk
                )
                if not same or _slot_of(by_given) != slot:
                    errors.append(
                        RowError(
                            ln.row,
                            "sku",
                            "Bu SKU başka bir ürüne veya seçenek değerlerine ait.",
                        ),
                    )
                    continue
                match = by_given
            elif match is not None and ln.sku and match.sku != ln.sku:
                errors.append(
                    RowError(
                        ln.row,
                        "sku",
                        "Bu ürün ve seçenek değerleri zaten "
                        f"{match.sku} SKU'su ile var.",
                    ),
                )
                continue
            if match is not None:
                ln.variant = match
        if plan.product is not None and set(known) - seen:
            # A partial file must not reprice the variants it leaves out.
            plan.price = plan.product.profile.shelf_price


def _product_changes(p: ProductPlan) -> dict[str, object]:
    """The Product-level fields the file would change on an existing Product.

    One rule for the preview and for `apply`. A blank description or Fit note, or a
    missing KDV, never clears what is stored, so only a non-blank, different value
    counts.
    """
    if p.product is None:
        return {}
    profile = p.product.profile
    changes: dict[str, object] = {}
    if profile.shelf_price != p.price:
        changes["shelf_price"] = p.price
    if p.kdv is not None and profile.kdv_rate != p.kdv:
        changes["kdv_rate"] = p.kdv
    if p.description and p.product.description != p.description:
        changes["description"] = p.description
    if p.fit_note and profile.fit_note != p.fit_note:
        changes["fit_note"] = p.fit_note
    return changes


def _classify(
    plans: list[ProductPlan],
    errors: list[RowError],
) -> None:
    """Decide create / update / unchanged per line and check price rules."""
    variant_ids = [ln.variant.product_id for p in plans for ln in p.lines if ln.variant]
    records: dict[int, StockRecord] = stock.records_for(variant_ids)
    for plan in plans:
        profile = plan.product.profile if plan.product else None
        plan.changed = bool(_product_changes(plan))
        for ln in plan.lines:
            if (
                profile is not None
                and profile.shelf_price != plan.price
                and profile.old_price is not None
                and profile.old_price <= plan.price
            ):
                errors.append(
                    RowError(
                        ln.row,
                        "shelf_price_try",
                        "Eski fiyat satış fiyatından yüksek olmalı; önce eski fiyatı "
                        "düzenleyin.",
                    ),
                )
            if ln.variant is None:
                ln.action = "create"
                continue
            vp = ln.variant
            record = records.get(vp.product_id)
            wanted = None if ln.price == plan.price else ln.price
            changed = (
                wanted != vp.price_override
                or (record is not None and record.num_in_stock != ln.quantity)
                or (profile is not None and profile.shelf_price != plan.price)
            )
            ln.action = "update" if changed else "unchanged"


def build_plan(raw: bytes) -> Plan:
    """Check the file against the catalogue; writes nothing."""
    rows, errors = _read(raw)
    cat = _Catalogue.load()
    lines = [
        ln
        for number, values in rows
        if (ln := _parse_line(number, values, cat, errors)) is not None
    ]
    plans = _group(lines, errors)
    by_product = _match_products(plans, cat, errors)
    _match_variants(plans, by_product, errors)
    _classify(plans, errors)
    plan = Plan(products=plans, errors=sorted(errors, key=lambda e: e.row))
    _collect_new(plan, cat)
    return plan


def _collect_new(plan: Plan, cat: _Catalogue) -> None:
    brands: dict[str, str] = {}
    categories: dict[tuple[str, ...], str] = {}
    for p in plan.products:
        if p.brand and _key(p.brand) not in cat.brands:
            brands.setdefault(_key(p.brand), p.brand)
        for depth in range(1, len(p.category) + 1):
            path = p.category[:depth]
            if cat.category(path) is None:
                categories.setdefault(
                    tuple(_key(x) for x in path),
                    " > ".join(path),
                )
    plan.new_brands = list(brands.values())
    plan.new_categories = list(categories.values())


# --- applying --------------------------------------------------------------------


def _ensure_parents(plan: Plan) -> tuple[dict, dict]:
    brands = {_key(b.name): b for b in Brand.objects.all()}
    cat = _Catalogue.load()
    for name in plan.new_brands:
        brands[_key(name)] = catalog.create_brand(name)
    categories: dict[tuple[str, ...], Category] = {}
    for p in plan.products:
        parent = None
        for depth in range(1, len(p.category) + 1):
            path = p.category[:depth]
            marker = tuple(_key(x) for x in path)
            node = categories.get(marker) or cat.category(path)
            if node is None:
                node = catalog.create_category(path[-1], parent=parent)
            categories[marker] = node
            parent = node
    return brands, categories


def _new_variant(
    actor: User,
    product: Product,
    ln: Line,
    override: Decimal | None,
) -> Product:
    """The Variant a line creates. A class with no Options already has its one
    Variant, made with the Product: the line fills that in."""
    if catalog.has_no_options(product.product_class):
        made = VariantProfile.objects.filter(parent=product).first()
        if made is not None:
            if ln.sku and ln.sku != made.sku:
                catalog.update_variant(actor, made.product, sku=ln.sku)
            return made.product
    return catalog.create_variant_from_values(
        product,
        value_ids=[v.pk for v in ln.values],
        sku=ln.sku or None,
        price_override=override,
    )


def _apply_product(
    actor: User,
    p: ProductPlan,
    refs: tuple[dict, dict],
    reason: str,
) -> None:
    brands, categories = refs
    if p.product is None:
        p.product = catalog.create_product(
            title=p.name,
            product_class=p.pclass,
            category=categories[tuple(_key(x) for x in p.category)],
            shelf_price=p.price,
            brand=brands.get(_key(p.brand)),
            kdv_rate=p.kdv,
            description=p.description or "",
            fit_note=p.fit_note,
        )
    else:
        changes = _product_changes(p)
        if changes:
            catalog.update_product(actor, p.product, **changes)
    for ln in p.lines:
        override = None if ln.price == p.price else ln.price
        if ln.variant is None:
            variant = _new_variant(actor, p.product, ln, override)
            current = 0
        else:
            variant = ln.variant.product
            if ln.variant.price_override != override:
                catalog.update_variant(actor, variant, price_override=override)
            record = stock.record_for(variant)
            current = record.num_in_stock if record else 0
        if ln.quantity != current:
            stock.adjust(actor, variant, delta=ln.quantity - current, reason=reason)


def _fail(errors: list[RowError]) -> UnprocessableError:
    lines = [f"Satır {e.row}, {e.column or 'satır'}: {e.message}" for e in errors]
    shown = lines[:MAX_ERRORS_SHOWN]
    if len(lines) > len(shown):
        shown.append(f"… ve {len(lines) - len(shown)} hata daha.")
    msg = "Dosyada hatalar var; hiçbir şey kaydedilmedi."
    return UnprocessableError(msg, fields={"file": shown})


def preview(raw: bytes) -> Plan:
    return build_plan(raw)


@transaction.atomic
def run(actor: User, filename: str, raw: bytes) -> Plan:
    """Apply the file, all rows or none; one audit entry for the run."""
    plan = build_plan(raw)
    if plan.errors:
        raise _fail(plan.errors)
    name = filename.strip()[:100] or "dosya.csv"
    refs = _ensure_parents(plan)
    for p in plan.products:
        _apply_product(actor, p, refs, f"İçe aktarma: {name}")
    counts = plan.counts()
    audit.record(
        actor,
        audit.Action.CATALOGUE_IMPORT,
        target=("catalogue_import", name),
        summary=(
            f"Katalog içe aktarma: {name} "
            f"({counts['variants_to_create']} yeni, "
            f"{counts['variants_to_update']} güncellenen varyant)"
        ),
        after={"file": name, **counts},
    )
    return plan
