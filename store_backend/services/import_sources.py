# ruff: noqa: EM101, TRY003
"""XML Import sources (Owner only): validation of how a file maps to store fields.

A source is saved only when it is complete, so a later fetch can rely on it. The mapping
paths are the plain field paths `xml_inspect` shows: `title`, `images/image`, `@id`,
`price/@currency`, `g:price`.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP
from decimal import Decimal
from decimal import InvalidOperation

from django.db import transaction
from oscar.apps.catalogue.models import Category
from oscar.apps.catalogue.models import ProductClass

from store_backend.api.errors import ConflictError
from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import ImportRun
from store_backend.catalog.models import ImportSource
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionValue
from store_backend.services import safe_fetch
from store_backend.services import xml_inspect

logger = logging.getLogger(__name__)

NESTED = ImportSource.Shape.NESTED.value
FLAT = ImportSource.Shape.FLAT.value
BOTH = (NESTED, FLAT)
NAME_MAX = 100
PATH_MAX = 200
ELEMENT_PATH_MAX = 500  # the column's length
VALUE_MAX = 200
URL_MAX = 2000
# Minutes between scheduled fetches: the steps of the Dashboard's slider.
PERIODS = (5, 10, 15, 30, 45, 60, 120, 180, 240, 360, 480, 720, 1080, 1440, 2160, 2880)
FETCH_DEADLINE = 25
FETCH_REDIRECTS = 3
FETCH_TYPES = (
    "application/xml",
    "text/xml",
    "application/rss+xml",
    "application/atom+xml",
    "text/plain",
    "application/octet-stream",
)
MARKUP_MIN = Decimal("0.01")
MARKUP_MAX = Decimal(20)
ROUNDINGS = (1, 5, 10)
OPTION_PREFIX = "option:"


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
    StoreField("barcode", "Barkod", "variant"),
    StoreField("stock", "Stok", "variant"),
    StoreField("variant_price", "Varyant fiyatı", "variant"),
    StoreField("variant_photos", "Varyant fotoğrafları", "variant", multiple=True),
)
KEYS = {f.key: f for f in FIELDS}


def option_key(option_id: int) -> str:
    """The mapping key of the file field that holds a Variant's value of this Option.
    Options are the Owner's, so they are not in `FIELDS`."""
    return f"{OPTION_PREFIX}{option_id}"


def option_id_of(key: str) -> int | None:
    """The Option a mapping key names, or None for a fixed store field."""
    if key.startswith(OPTION_PREFIX) and key[len(OPTION_PREFIX) :].isdecimal():
        return int(key[len(OPTION_PREFIX) :])
    return None


def level_of(key: str) -> str:
    return "variant" if option_id_of(key) is not None else KEYS[key].level


@dataclass(frozen=True)
class Overwritable:
    key: str
    label: str
    default: bool


# What a re-import may be allowed to overwrite. Category, photos, barcode and Option
# values are not offered: moving a product is the Owner's call, the rest identify it.
OVERWRITABLE = (
    Overwritable("cost_price", "Maliyet fiyatı", default=True),
    Overwritable("price", "Satış fiyatı (kaynağın fiyat kuralıyla)", default=False),
    Overwritable("stock", 'Stok (yalnızca "benim stoğum" kaynaklarında)', default=True),
    Overwritable("title", "Ürün adı", default=False),
    Overwritable("description", "Açıklama", default=False),
    Overwritable("brand", "Marka", default=False),
    Overwritable("gender", "Cinsiyet", default=False),
    Overwritable("age_group", "Yaş grubu", default=False),
)
OVERWRITE_KEYS = [o.key for o in OVERWRITABLE]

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
    url = _clean_url(data.get("url"))
    return {
        "name": name,
        "shape": shape,
        "item_path": item,
        "variant_path": variant,
        "group_field": group,
        "mapping": _clean_mapping(data.get("mapping") or {}, shape),
        **_clean_matches(data),
        **_clean_rules(data),
        "url": url,
        "fetch_every_minutes": _clean_period(data.get("fetch_every_minutes"), url),
    }


def _clean_url(raw: object) -> str:
    """The address to fetch from, or "" for none; refused unless it could be fetched.

    The link carries its own token, so there are no username or password fields and the
    refusal never repeats what was typed.
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    if len(text) > URL_MAX:
        raise _bad("url", f"Adres en fazla {URL_MAX} karakter olabilir.")
    try:
        text, parts = safe_fetch.check_url(text)
        host = parts.hostname or ""
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass  # a name: it is looked up, and judged, when the file is fetched
        else:
            if not safe_fetch.is_allowed_address(host):
                raise safe_fetch.FetchError("address")
    except safe_fetch.FetchError as error:
        raise _bad("url", error.message) from None
    return text


def _clean_period(raw: int | None, url: str) -> int | None:
    """Minutes between the fetches the address gets on its own; None is off."""
    if raw is None:
        return None
    if raw not in PERIODS:
        raise _bad(
            "fetch_every_minutes",
            "Otomatik getirme aralığını 5 dakika ile 48 saat arasındaki "
            "adımlardan seçin.",
        )
    if not url:
        raise _bad("fetch_every_minutes", "Otomatik getirme için önce bir adres girin.")
    return raw


def _clean_rules(data: dict) -> dict:
    mode = data.get("stock_mode") or ImportSource.StockMode.THEIRS.value
    if mode not in ImportSource.StockMode.values:
        raise _bad("stock_mode", "Stok kaynağı: kendi stokum ya da onların stoğu.")
    markup = data.get("price_markup")
    if markup is not None:
        try:
            markup = Decimal(str(markup))
        except InvalidOperation:
            markup = None
        if markup is None or not MARKUP_MIN <= markup <= MARKUP_MAX:
            raise _bad("price_markup", "Çarpan 0,01 ile 20 arasında olmalı.")
    rounding = data.get("price_round", 1)
    if rounding not in ROUNDINGS:
        raise _bad("price_round", "Yuvarlama 1, 5 ya da 10 TL olabilir.")
    overwrite = data.get("overwrite")
    if overwrite is None:
        overwrite = [o.key for o in OVERWRITABLE if o.default]
    unknown = [k for k in overwrite if k not in OVERWRITE_KEYS]
    if unknown or len(set(overwrite)) != len(overwrite):
        raise _bad("overwrite", "Üzerine yazılabilecek alanları listeden seçin.")
    return {
        "stock_mode": mode,
        "price_markup": markup,
        "price_round": rounding,
        "overwrite": [k for k in OVERWRITE_KEYS if k in overwrite],
    }


def _value(raw: object, field: str) -> str:
    """A value as the file writes it: trimmed, not empty, not absurdly long."""
    text = str(raw).strip()
    if not text or len(text) > VALUE_MAX:
        raise _bad(field, "Dosyadaki değer boş ya da çok uzun.")
    return text


def _exists(model: type, pk: object, field: str, what: str) -> int:
    if not isinstance(pk, int) or isinstance(pk, bool):
        raise _bad(field, f"{what} seçin.")
    if not model.objects.filter(pk=pk).exists():
        raise _bad(field, f"{what} bulunamadı.")
    return pk


def _clean_matches(data: dict) -> dict:
    """The saved matches, each pointing at something that exists."""
    default = data.get("default_product_class")
    if default is not None:
        default = _exists(ProductClass, default, "default_product_class", "Ürün sınıfı")
    categories = {}
    for value, given in (data.get("category_matches") or {}).items():
        match = given or {}
        categories[_value(value, "category_matches")] = {
            "category": _exists(
                Category,
                match.get("category"),
                "category_matches",
                "Kategori",
            ),
            "product_class": (
                None
                if match.get("product_class") is None
                else _exists(
                    ProductClass,
                    match["product_class"],
                    "category_matches",
                    "Ürün sınıfı",
                )
            ),
        }
    return {
        "default_product_class_id": default,
        "category_matches": categories,
        "option_matches": _clean_option_matches(data.get("option_matches") or {}),
    }


def _clean_option_matches(raw: dict) -> dict[str, dict[str, int]]:
    """Option id -> file value -> that Option's value id, each of them existing."""
    out: dict[str, dict[str, int]] = {}
    for option_id, matches in raw.items():
        if (
            not str(option_id).isdecimal()
            or not Option.objects.filter(
                pk=int(option_id),
            ).exists()
        ):
            raise _bad("option_matches", "Seçenek bulunamadı.")
        found = {}
        for file_value, value_id in (matches or {}).items():
            if not isinstance(value_id, int) or isinstance(value_id, bool):
                raise _bad("option_matches", "Değer seçin.")
            if not OptionValue.objects.filter(
                pk=value_id,
                option_id=int(option_id),
            ).exists():
                raise _bad("option_matches", "Değer bu seçeneğe ait değil.")
            found[_value(file_value, "option_matches")] = value_id
        if found:
            out[str(int(option_id))] = found
    return out


def _option_path(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > PATH_MAX or not _FIELD_PATH.match(text):
        raise _bad("mapping", "Seçenek için geçerli bir alan yolu değil.")
    return text


def _clean_mapping(raw: dict, shape: str) -> dict[str, str]:
    unknown = sorted(k for k in raw if k not in KEYS and option_id_of(k) is None)
    if unknown:
        raise _bad("mapping", f"Bilinmeyen alan: {unknown[0]}")
    option_ids = {i for k in raw if (i := option_id_of(k)) is not None}
    if option_ids - set(
        Option.objects.filter(pk__in=option_ids).values_list("pk", flat=True),
    ):
        raise _bad("mapping", "Eşlenen seçenek bulunamadı.")
    mapping = {}
    for key, value in raw.items():
        path = _field_path(key, value) if key in KEYS else _option_path(value)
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
        "default_product_class": source.default_product_class_id,
        "category_matches": source.category_matches,
        "option_matches": source.option_matches,
        "stock_mode": source.stock_mode,
        "price_markup": source.price_markup,
        "price_round": source.price_round,
        "overwrite": source.overwrite,
        "url": source.url,
        "fetch_every_minutes": source.fetch_every_minutes,
    }
    if not str(changes.get("url") or "").strip() and "url" in changes:
        # Without an address there is nothing to fetch: the schedule goes off with it,
        # unless this same change asks for one (which is then refused).
        current["fetch_every_minutes"] = None
    values = clean({**current, **changes})
    _check_name_free(values["name"], ignore=source.pk)
    for key, value in values.items():
        setattr(source, key, value)
    source.save()
    return source


def forget_option(option_id: int) -> None:
    """A deleted Option leaves every source's mapping and matches (they would refuse
    each later save, and the editor shows no field to clear them)."""
    key = option_key(option_id)
    for source in ImportSource.objects.all():
        if key in source.mapping or str(option_id) in source.option_matches:
            source.mapping = {k: v for k, v in source.mapping.items() if k != key}
            source.option_matches = {
                k: v for k, v in source.option_matches.items() if k != str(option_id)
            }
            source.save(update_fields=["mapping", "option_matches"])


def forget_value(value_id: int) -> None:
    """A deleted Option value leaves every source's matches."""
    for source in ImportSource.objects.exclude(option_matches={}):
        pruned = {
            option_id: {f: v for f, v in matches.items() if v != value_id}
            for option_id, matches in source.option_matches.items()
        }
        pruned = {k: v for k, v in pruned.items() if v}
        if pruned != source.option_matches:
            source.option_matches = pruned
            source.save(update_fields=["option_matches"])


def price_for(file_price: Decimal, markup: Decimal | None, step: int = 1) -> Decimal:
    """The selling price: the file price, or price x markup rounded to `step` TL."""
    if markup is None:
        return file_price
    raw = file_price * markup
    return (raw / step).to_integral_value(rounding=ROUND_HALF_UP) * step


def fetch_file(source: ImportSource) -> bytes:
    """The source's file, read from its address through the guarded fetch.

    The address may carry a token, so nothing here logs it, and a failure is reported
    in words that never repeat it. Nothing is stored: a failed fetch changes nothing.
    """
    if not source.url:
        raise UnprocessableError("Bu kaynağın bir adresi yok.")
    try:
        return safe_fetch.fetch(
            source.url,
            max_bytes=xml_inspect.MAX_BYTES,
            allowed_types=FETCH_TYPES,
            deadline=FETCH_DEADLINE,
            max_redirects=FETCH_REDIRECTS,
        ).data
    except safe_fetch.FetchError as error:
        message = f"Dosya adresten alınamadı: {error.message}"
        raise UnprocessableError(message) from None
    except Exception:  # noqa: BLE001
        # not exc_info: a traceback would carry the address
        logger.error("Import source %s: fetching its file failed", source.pk)  # noqa: TRY400
        raise UnprocessableError("Dosya adresten alınamadı.") from None


def run_counts(run: ImportRun) -> dict[str, int]:
    """How many items ended each way (created, updated, skipped, failed ...)."""
    counts: dict[str, int] = {}
    for result in run.results:
        counts[result["outcome"]] = counts.get(result["outcome"], 0) + 1
    return counts


def last_scheduled_run(source: ImportSource) -> ImportRun | None:
    return source.runs.filter(trigger=ImportRun.Trigger.SCHEDULED).first()


def waiting_new(source: ImportSource) -> int:
    """New items the last scheduled fetch left for review, while nothing newer ran.

    Any later run (by hand, say) has dealt with the file again, so what waited no
    longer says anything.
    """
    latest = source.runs.first()
    if latest is None or latest.trigger != ImportRun.Trigger.SCHEDULED:
        return 0
    return latest.waiting
