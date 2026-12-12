"""Planning an XML import: match a file's values to the store's, without writing.

`plan` reads the file through the source's mapping and decides, per product, whether it
is **new** (to be created as a draft), **linked** (one of its Variants already exists by
barcode, so the product is not duplicated), **known** (the source brought it in before)
or **skipped** (with the reasons). Titles are never used to match. Nothing is written:
`xml_import_apply` creates what the Owner ticked from the same plan.

A Variant's value of each Option of the Product class is read from the file field the
source maps to that Option. A file value matches when the source maps it to a value of
the Option, or else when it is exactly (ignoring case) the name of an active value. A
value that matches neither skips the whole Product.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from dataclasses import field
from decimal import Decimal
from decimal import InvalidOperation
from typing import TYPE_CHECKING

from oscar.apps.catalogue.models import Category
from oscar.apps.catalogue.models import ProductClass

from store_backend.catalog.models import AgeGroup
from store_backend.catalog.models import Brand
from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Gender
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import VariantProfile
from store_backend.services import import_brake
from store_backend.services import import_html
from store_backend.services import import_sources
from store_backend.services import stock
from store_backend.services import xml_items
from store_backend.services import xml_reimport

if TYPE_CHECKING:
    from store_backend.catalog.models import ImportSource

NEW = "new"
LINKED = "linked"
UPDATE = "update"  # known, and the file differs in a field the source may overwrite
UNCHANGED = "unchanged"  # known, and nothing it may overwrite differs
SKIPPED = "skipped"
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
MAX_PRICE = Decimal("9999999.99")


@dataclass
class PlannedVariant:
    code: str
    value_ids: list[int]  # one per Option of the class, in its order
    options: list[str]  # the same values' names
    barcode: str | None
    barcode_exists: bool
    file_stock: int | None
    stock_applies: bool
    price: str | None = None  # the Variant's own selling price, when it differs
    photos: list[str] = field(default_factory=list)  # tagged with photo_value_id
    photo_value_id: int | None = None  # its value of the Photo-changing Option


@dataclass
class PlannedItem:
    code: str
    title: str
    status: str
    reasons: list[str] = field(default_factory=list)
    category_id: int | None = None
    category: str | None = None
    product_class_id: int | None = None
    product_class: str | None = None
    price: str | None = None
    brand: str | None = None
    brand_is_new: bool = False
    description: str = ""
    description_cut: bool = False
    gender: str = ""
    age_group: str = ""
    photos: list[str] = field(default_factory=list)  # shared by every variant
    variants: list[PlannedVariant] = field(default_factory=list)
    file_price: str | None = None  # the supplier's price: the Product's cost price
    product_id: int | None = None  # of a known item
    changes: list[xml_reimport.PlannedChange] = field(default_factory=list)
    new_variants: list[str] = field(default_factory=list)  # in the file, not known
    missing_variants: list[str] = field(default_factory=list)  # known, not in the file

    @property
    def photo_count(self) -> int:
        return len(self.photos) + sum(len(v.photos) for v in self.variants)


@dataclass
class FileValue:
    """A value the file uses (a category or Option value) and whether it is matched."""

    value: str
    count: int
    matched: bool


@dataclass
class OptionFileValues:
    """The values the file holds for one mapped Option."""

    option_id: int
    name: str
    values: list[FileValue]


@dataclass
class MissingItem:
    """An item the source imported before that this file does not have."""

    code: str
    title: str


@dataclass
class Plan:
    items: list[PlannedItem]
    categories: list[FileValue] = field(default_factory=list)
    options: list[OptionFileValues] = field(default_factory=list)
    missing: list[MissingItem] = field(default_factory=list)
    brake: import_brake.Brake = field(default_factory=import_brake.Brake)

    def counts(self) -> dict[str, int]:
        return {
            status: sum(1 for i in self.items if i.status == status)
            for status in (NEW, LINKED, UPDATE, UNCHANGED, SKIPPED)
        }


def _first(values: dict[str, list[str]], key: str) -> str:
    found = values.get(key)
    return found[0].strip() if found else ""


def _money(text: str) -> Decimal | None:
    """The first number in `text` ("199,90", "100.00 TRY"), or None."""
    match = _NUMBER.search(text)
    if not match:
        return None
    try:
        value = Decimal(match.group().replace(",", "."))
    except InvalidOperation:
        return None
    return value if Decimal(0) < value <= MAX_PRICE else None


def _whole(text: str) -> int | None:
    match = _NUMBER.search(text)
    return int(Decimal(match.group().replace(",", "."))) if match else None


def _selling(source: ImportSource, file_price: Decimal) -> str:
    """The selling price by the source's rule, as `199.90`."""
    price = import_sources.price_for(
        file_price,
        source.price_markup,
        source.price_round,
    )
    return f"{price:.2f}"


class _Context:
    """Everything the plan looks up, fetched once for the whole file."""

    def __init__(self, source: ImportSource, items: list[xml_items.RawItem]) -> None:
        self.source = source
        self.categories = {c.pk: c for c in Category.objects.all()}
        self.classes = {c.pk: c for c in ProductClass.objects.select_related("profile")}
        self.picks: dict[int, list[ClassOption]] = {}
        for pick in ClassOption.objects.select_related("option").order_by("position"):
            self.picks.setdefault(pick.product_class_id, []).append(pick)
        self.values_by_id = {v.pk: v for v in OptionValue.objects.all()}
        self.values_by_name = {
            (v.option_id, v.name.casefold()): v
            for v in self.values_by_id.values()
            if v.is_active
        }
        self.brands = {b.name.lower() for b in Brand.objects.all()}
        wanted = {
            b
            for item in items
            for variant in item.variants
            for b in variant.get("barcode", [])
        }
        self.barcodes = dict(
            VariantProfile.objects.filter(barcode__in=wanted).values_list(
                "barcode",
                "pk",
            ),
        )
        self.known = _known_items(source)
        self.seen_barcodes: set[str] = set()
        self.seen_slots: set[frozenset[int]] = set()  # of the item being planned
        self.seen_photos: set[str] = set()  # of the item being planned

    def match_value(self, option_id: int, file_value: str) -> OptionValue | None:
        """The store value a file value stands for: the source's own match, else the
        active value of that exact name. Never a value of another Option."""
        chosen = self.source.option_matches.get(str(option_id), {}).get(file_value)
        if chosen is not None:
            value = self.values_by_id.get(chosen)
            if value is not None and value.option_id == option_id and value.is_active:
                return value
            return None
        return self.values_by_name.get((option_id, file_value.casefold()))


def _known_items(source: ImportSource) -> dict[str, xml_reimport.Known]:
    """What the shop has now for each item this source imported before."""
    imported = source.imported_items.select_related("product__profile__brand")
    variants = source.imported_variants.select_related("variant")
    stocks = stock.records_for([v.variant_id for v in variants])
    by_product: dict[int, dict[str, xml_reimport.KnownVariant]] = {}
    for link in variants:
        record = stocks.get(link.variant_id)
        by_product.setdefault(link.variant.parent_id, {})[link.code] = (
            xml_reimport.KnownVariant(None if record is None else record.num_in_stock)
        )
    known = {}
    for link in imported:
        product, profile = link.product, link.product.profile
        known[link.code] = xml_reimport.Known(
            product_id=product.pk,
            title=product.title,
            cost_price=None
            if profile.cost_price is None
            else f"{profile.cost_price:.2f}",
            price=f"{profile.shelf_price:.2f}",
            description=product.description,
            brand=profile.brand.name if profile.brand else None,
            gender=profile.gender,
            age_group=profile.age_group,
            variants=by_product.get(product.pk, {}),
        )
    return known


def plan(source: ImportSource, raw: bytes) -> Plan:
    items = xml_items.read(raw, source)
    context = _Context(source, items)
    planned = [_plan_item(context, item) for item in items]
    in_file = {i.code for i in planned}
    missing = [
        MissingItem(code, known.title)
        for code, known in sorted(context.known.items())
        if code not in in_file
    ]
    return Plan(
        planned,
        _categories(source, items),
        _option_values(context, items),
        missing,
        import_brake.check(
            known=len(context.known),
            in_file=len(planned),
            missing=len(missing),
            price_changes=_price_changes(planned),
        ),
    )


def _price_changes(items: list[PlannedItem]) -> list[import_brake.PriceChange]:
    """The prices a re-import would write, for the brake to look at."""
    kinds = {"cost_price": "cost", "price": "selling"}
    return [
        import_brake.PriceChange(
            item.code,
            kinds[c.field],
            Decimal(c.old),
            Decimal(c.new),
        )
        for item in items
        for c in item.changes
        if c.field in kinds and c.old is not None and c.new is not None
    ]


def _listed(counter: Counter, matched) -> list[FileValue]:
    rows = [(v, n) for v, n in counter.items() if v]
    rows.sort(key=lambda row: (-row[1], row[0]))
    return [FileValue(v, n, matched(v)) for v, n in rows]


def _categories(
    source: ImportSource,
    items: list[xml_items.RawItem],
) -> list[FileValue]:
    """Each category the file uses (per product) and whether it is matched."""
    counter = Counter(_first(i.product, "category") for i in items)
    return _listed(counter, lambda v: v in source.category_matches)


def _option_values(
    ctx: _Context,
    items: list[xml_items.RawItem],
) -> list[OptionFileValues]:
    """For each Option the source maps a field to, the values the file holds there."""
    source = ctx.source
    ids = [i for key in source.mapping if (i := import_sources.option_id_of(key))]
    found = []
    for option in Option.objects.filter(pk__in=ids).order_by("pk"):
        key = import_sources.option_key(option.pk)
        counter = Counter(_first(v, key) for i in items for v in i.variants)
        found.append(
            OptionFileValues(
                option.pk,
                option.name,
                _listed(
                    counter,
                    lambda v, option=option: ctx.match_value(option.pk, v) is not None,
                ),
            ),
        )
    return found


def _plan_item(ctx: _Context, raw: xml_items.RawItem) -> PlannedItem:  # noqa: C901, PLR0911
    source = ctx.source
    title = _first(raw.product, "title")
    item = PlannedItem(code=raw.code or "", title=title, status=NEW)

    def skip(reason: str) -> PlannedItem:
        item.status = SKIPPED
        item.reasons.append(reason)
        return item

    if not raw.code:
        return skip("Ürün kodu dosyada yok.")
    if raw.code in ctx.known:
        return _plan_known(ctx, raw, ctx.known[raw.code])
    if not title:
        return skip("Ürün adı dosyada yok.")
    file_price = _money(_first(raw.product, "price"))
    if file_price is None:
        return skip(f"Fiyat okunamadı: {_first(raw.product, 'price') or 'boş'}.")
    item.price = _selling(source, file_price)
    item.file_price = f"{file_price:.2f}"

    category_value = _first(raw.product, "category")
    match = source.category_matches.get(category_value)
    if match is None:
        return skip(f"Kategori eşlenmedi: {category_value or 'boş'}.")
    category = ctx.categories.get(match["category"])
    pclass = ctx.classes.get(
        match.get("product_class") or source.default_product_class_id,
    )
    if category is None:
        return skip(f"Eşlenen kategori artık yok: {category_value}.")
    if pclass is None:
        return skip(f"Ürün sınıfı seçilmedi (kategori: {category_value}).")
    item.category_id, item.category = category.pk, category.name
    item.product_class_id, item.product_class = pclass.pk, pclass.name

    brand = _first(raw.product, "brand")
    if brand:
        item.brand = brand
        item.brand_is_new = brand.lower() not in ctx.brands
    converted = import_html.to_markdown(_first(raw.product, "description"))
    item.description, item.description_cut = converted.text, converted.cut
    gender = _first(raw.product, "gender").lower()
    item.gender = gender if gender in Gender.values else ""
    age_group = _first(raw.product, "age_group").lower()
    item.age_group = age_group if age_group in AgeGroup.values else ""

    item.photos = list(dict.fromkeys(raw.product.get("photos", [])))
    ctx.seen_photos = set(item.photos)
    ctx.seen_slots = set()
    if not raw.variants:
        return skip("Ürünün varyantı yok.")
    picks = ctx.picks.get(pclass.pk, [])
    for variant in raw.variants:
        reason = _plan_variant(ctx, item, variant, picks, file_price)
        if reason:
            item.variants = []
            return skip(reason)
    if any(v.barcode_exists for v in item.variants):
        item.status = LINKED
        item.reasons.append(
            "Bir varyantı barkodla mağazada var; bağlanır, ürün tekrar açılmaz.",
        )
    return item


def _plan_variant(
    ctx: _Context,
    item: PlannedItem,
    values: dict[str, list[str]],
    picks: list[ClassOption],
    file_price: Decimal,
) -> str | None:
    """Add the Variant to the item, or return why the whole item must be skipped."""
    source = ctx.source
    code = _first(values, "variant_code")
    if not code:
        return "Varyant kodu dosyada yok."
    chosen: list[OptionValue] = []
    photo_value: OptionValue | None = None
    for pick in picks:
        name = pick.option.name
        key = import_sources.option_key(pick.option_id)
        if key not in source.mapping:
            return f"{name} için dosyada bir alan eşlenmedi."
        file_value = _first(values, key)
        value = ctx.match_value(pick.option_id, file_value)
        if value is None:
            return f"{name} değeri eşlenmedi: {file_value or 'boş'} (varyant {code})."
        chosen.append(value)
        if pick.changes_photos:
            photo_value = value
    slot = frozenset(v.pk for v in chosen)
    if slot in ctx.seen_slots:
        return f"Aynı seçenek değerleri iki varyantta var (varyant {code})."
    ctx.seen_slots.add(slot)
    barcode = _first(values, "barcode") or None
    exists = bool(barcode and barcode in ctx.barcodes)
    if barcode and not exists:
        if barcode in ctx.seen_barcodes:
            return f"Barkod dosyada birden çok kez geçiyor: {barcode}."
        ctx.seen_barcodes.add(barcode)
    stock = _whole(_first(values, "stock"))
    own_price = None
    variant_price = _money(_first(values, "variant_price"))
    if variant_price is not None:
        selling = _selling(source, variant_price)
        own_price = selling if selling != item.price else None
    item.variants.append(
        PlannedVariant(
            code=code,
            value_ids=[v.pk for v in chosen],
            options=[v.name for v in chosen],
            barcode=barcode,
            barcode_exists=exists,
            file_stock=stock,
            stock_applies=source.stock_mode == "mine" and stock is not None,
            price=own_price,
            photos=_new_photos(ctx, values),
            photo_value_id=photo_value.pk if photo_value else None,
        ),
    )
    return None


def _new_photos(ctx: _Context, values: dict[str, list[str]]) -> list[str]:
    """A Variant's photo URLs not already listed for the item (shared ones win)."""
    fresh = [
        u
        for u in dict.fromkeys(values.get("variant_photos", []))
        if u not in ctx.seen_photos
    ]
    ctx.seen_photos.update(fresh)
    return fresh


def _plan_known(
    ctx: _Context,
    raw: xml_items.RawItem,
    known: xml_reimport.Known,
) -> PlannedItem:
    """An item this source imported before: what a newer file would change."""
    source = ctx.source
    item = PlannedItem(
        code=raw.code or "",
        title=_first(raw.product, "title") or known.title,
        status=UNCHANGED,
        product_id=known.product_id,
    )
    price_text = _first(raw.product, "price")
    file_price = _money(price_text)
    needs_price = {"cost_price", "price"} & set(source.overwrite)
    if needs_price and file_price is None:
        item.status = SKIPPED
        item.reasons.append(f"Fiyat okunamadı: {price_text or 'boş'}.")
        return item
    description = _first(raw.product, "description")
    gender = _first(raw.product, "gender").lower()
    age_group = _first(raw.product, "age_group").lower()
    wanted = xml_reimport.Wanted(
        cost_price=None if file_price is None else f"{file_price:.2f}",
        price=None if file_price is None else _selling(source, file_price),
        title=_first(raw.product, "title"),
        description=import_html.to_markdown(description).text if description else None,
        brand=_first(raw.product, "brand"),
        gender=gender if gender in Gender.values else "",
        age_group=age_group if age_group in AgeGroup.values else "",
        stock={
            code: _whole(_first(v, "stock"))
            for v in raw.variants
            if (code := _first(v, "variant_code"))
        },
    )
    result = xml_reimport.compare(
        overwrite=source.overwrite,
        stock_mode=source.stock_mode,
        known=known,
        wanted=wanted,
    )
    item.changes = result.changes
    item.new_variants = result.new_variants
    item.missing_variants = result.missing_variants
    if result.changes:
        item.status = UPDATE
    else:
        item.reasons.append("Değişiklik yok.")
    return item
