# ruff: noqa: EM101, TRY003
"""The Owner's Options screen and a Product class's choice of Options (ADR 0018).

An Option is shared by the whole store; a value in use is deactivated, never deleted.
A class picks zero to three Options in order, at most one of which changes the Photos,
and no two with the same meaning. The pick is locked once the class has Products, since
every Variant holds a value of each Option the class had.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import Count
from django.db.models import Max

from store_backend.api.errors import ConflictError
from store_backend.api.errors import NotFoundError
from store_backend.api.errors import UnprocessableError
from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionMeaning
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import VariantOptionValue
from store_backend.services import audit
from store_backend.services import import_sources
from store_backend.services import product_classes

if TYPE_CHECKING:
    from oscar.apps.catalogue.models import ProductClass

    from store_backend.users.models import User

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,15}$")
NAME_MAX = 64
MAX_CLASS_OPTIONS = 3
MEANINGS = {m.value for m in OptionMeaning}
TURKISH = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgioscCGIOSC")


def _invalid(field: str, message: str) -> UnprocessableError:
    return UnprocessableError(message, fields={field: [message]})


def _conflict(code: str, message: str, field: str = "name") -> ConflictError:
    return ConflictError(message, code=code, fields={field: [message]})


def _name(value: object) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not name:
        raise _invalid("name", "Ad girin.")
    if len(name) > NAME_MAX:
        raise _invalid("name", f"Ad en fazla {NAME_MAX} karakter olabilir.")
    return name


def _meaning(value: object) -> str:
    meaning = value or ""
    if meaning not in MEANINGS and meaning != "":
        raise _invalid("meaning", "Geçerli bir anlam seçin.")
    return str(meaning)


def _get_option(option_id: int) -> Option:
    option = Option.objects.select_for_update().filter(pk=option_id).first()
    if option is None:
        raise NotFoundError("Seçenek bulunamadı.")
    return option


def _get_value(value_id: int) -> OptionValue:
    value = (
        OptionValue.objects.select_for_update(of=("self",))
        .select_related("option")
        .filter(pk=value_id)
        .first()
    )
    if value is None:
        raise NotFoundError("Değer bulunamadı.")
    return value


def value_usage(value: OptionValue) -> dict[str, int]:
    """The Variants and Photos that hold this value (what blocks deleting it)."""
    return {
        "variants": VariantOptionValue.objects.filter(value=value).count(),
        "photos": ProductPhoto.objects.filter(option_value=value).count(),
    }


def _option_snapshot(option: Option) -> dict:
    return {"name": option.name, "meaning": option.meaning}


def _value_snapshot(value: OptionValue) -> dict:
    return {
        "name": value.name,
        "code": value.code,
        "hex_code": value.hex_code,
        "is_active": value.is_active,
    }


# --- reading ---------------------------------------------------------------


def list_options() -> list[dict]:
    """Every Option with its values (in order), what uses each, and its classes."""
    in_use = dict(
        VariantOptionValue.objects.values_list("value_id")
        .annotate(n=Count("pk"))
        .values_list("value_id", "n"),
    )
    photos = dict(
        ProductPhoto.objects.filter(option_value__isnull=False)
        .values_list("option_value_id")
        .annotate(n=Count("pk"))
        .values_list("option_value_id", "n"),
    )
    classes = dict(
        ClassOption.objects.values_list("option_id")
        .annotate(n=Count("pk"))
        .values_list("option_id", "n"),
    )
    return [
        {
            "id": option.pk,
            "name": option.name,
            "meaning": option.meaning,
            "class_count": classes.get(option.pk, 0),
            "values": [
                {
                    "id": v.pk,
                    "name": v.name,
                    "code": v.code,
                    "hex_code": v.hex_code or None,
                    "is_active": v.is_active,
                    "variant_count": in_use.get(v.pk, 0),
                    "photo_count": photos.get(v.pk, 0),
                }
                for v in option.values.all()
            ],
        }
        for option in Option.objects.prefetch_related("values").order_by("pk")
    ]


def option_dict(option_id: int) -> dict:
    return next(o for o in list_options() if o["id"] == option_id)


# --- Options ---------------------------------------------------------------


def _name_free(name: str, *, exclude: Option | None = None) -> None:
    clash = Option.objects.filter(name__iexact=name)
    if exclude is not None:
        clash = clash.exclude(pk=exclude.pk)
    if clash.exists():
        raise _conflict("option_taken", "Bu seçenek zaten var.")


@transaction.atomic
def create_option(actor: User, *, name: object, meaning: object = "") -> Option:
    clean = _name(name)
    kind = _meaning(meaning)
    _name_free(clean)
    option = Option.objects.create(name=clean, meaning=kind)
    audit.record(
        actor,
        audit.Action.OPTION_CREATED,
        target=option,
        summary=f"Seçenek oluşturuldu: {option.name}",
        after=_option_snapshot(option),
    )
    return option


def _meaning_clash(option: Option, meaning: str) -> bool:
    """Another Option of one of this Option's classes already has the meaning."""
    if not meaning:
        return False
    return (
        ClassOption.objects.filter(
            product_class__in=ClassOption.objects.filter(option=option).values(
                "product_class",
            ),
            option__meaning=meaning,
        )
        .exclude(option=option)
        .exists()
    )


@transaction.atomic
def update_option(
    actor: User,
    option_id: int,
    *,
    name: object | None = None,
    meaning: object | None = None,
) -> Option:
    option = _get_option(option_id)
    before = _option_snapshot(option)
    if name is not None:
        clean = _name(name)
        _name_free(clean, exclude=option)
        option.name = clean
    if meaning is not None:
        kind = _meaning(meaning)
        if kind != option.meaning and _meaning_clash(option, kind):
            raise _conflict(
                "meaning_taken",
                "Bu anlamda başka bir seçenek aynı sınıfta kullanılıyor.",
                "meaning",
            )
        option.meaning = kind
    option.save()
    after = _option_snapshot(option)
    if after != before:
        audit.record(
            actor,
            audit.Action.OPTION_EDITED,
            target=option,
            summary=f"Seçenek düzenlendi: {option.name}",
            before=before,
            after=after,
        )
    return option


@transaction.atomic
def delete_option(actor: User, option_id: int) -> None:
    option = _get_option(option_id)
    classes = ClassOption.objects.filter(option=option).count()
    variants = VariantOptionValue.objects.filter(option=option).count()
    if classes or variants:
        parts = []
        if classes:
            parts.append(f"{classes} ürün sınıfı")
        if variants:
            parts.append(f"{variants} varyant")
        raise _conflict(
            "option_in_use",
            f"Bu seçeneği {' ve '.join(parts)} kullanıyor; silinemez.",
        )
    audit.record(
        actor,
        audit.Action.OPTION_DELETED,
        target=option,
        summary=f"Seçenek silindi: {option.name}",
        before=_option_snapshot(option),
    )
    import_sources.forget_option(option.pk)
    option.delete()  # its values go with it; none is in use


# --- values ----------------------------------------------------------------


def _hex(option: Option, value: object) -> str:
    if value in (None, ""):
        return ""
    if option.meaning != OptionMeaning.COLOUR:
        raise _invalid("hex_code", "Yalnızca renk seçeneğinin değeri renk kodu taşır.")
    if not isinstance(value, str) or not HEX_RE.match(value):
        raise _invalid("hex_code", "Renk kodu #RRGGBB biçiminde olmalı.")
    return value.upper()


def _code(option: Option, value: object, *, exclude: OptionValue | None = None) -> str:
    code = str(value).strip().upper() if isinstance(value, str) else ""
    if not CODE_RE.match(code):
        raise _invalid("code", "Kod 1-16 karakter olmalı (harf, rakam, tire).")
    clash = option.values.filter(code=code)
    if exclude is not None:
        clash = clash.exclude(pk=exclude.pk)
    if clash.exists():
        raise _conflict("code_taken", "Bu kod bu seçenekte zaten var.", "code")
    return code


def _code_from(option: Option, name: str) -> str:
    letters = re.sub(r"[^A-Z0-9]", "", name.translate(TURKISH).upper())
    base = (letters[:3] if option.meaning == OptionMeaning.COLOUR else letters[:8]) or (
        "X"
    )
    taken = set(option.values.values_list("code", flat=True))
    if base not in taken:
        return base
    for n in range(2, 1000):
        candidate = f"{base[: 16 - len(str(n))]}{n}"
        if candidate not in taken:
            return candidate
    raise ConflictError  # pragma: no cover


def _value_name_free(
    option: Option,
    name: str,
    *,
    exclude: OptionValue | None = None,
) -> None:
    clash = option.values.filter(name__iexact=name)
    if exclude is not None:
        clash = clash.exclude(pk=exclude.pk)
    if clash.exists():
        raise _conflict("value_taken", "Bu değer bu seçenekte zaten var.")


@transaction.atomic
def create_value(
    actor: User,
    option_id: int,
    *,
    name: object,
    code: object | None = None,
    hex_code: object | None = None,
) -> OptionValue:
    option = _get_option(option_id)
    clean = _name(name)
    _value_name_free(option, clean)
    top = option.values.aggregate(top=Max("sort_order"))["top"]
    value = OptionValue.objects.create(
        option=option,
        name=clean,
        code=_code(option, code) if code else _code_from(option, clean),
        hex_code=_hex(option, hex_code),
        sort_order=0 if top is None else top + 1,
    )
    audit.record(
        actor,
        audit.Action.OPTION_VALUE_CREATED,
        target=value,
        summary=f"Değer eklendi: {option.name} / {value.name}",
        after=_value_snapshot(value),
    )
    return value


@transaction.atomic
def update_value(  # noqa: PLR0913
    actor: User,
    value_id: int,
    *,
    name: object | None = None,
    code: object | None = None,
    hex_code: object | None = None,
    is_active: object | None = None,
    hex_given: bool = False,
) -> OptionValue:
    value = _get_value(value_id)
    option = value.option
    before = _value_snapshot(value)
    if name is not None:
        clean = _name(name)
        _value_name_free(option, clean, exclude=value)
        value.name = clean
    if code is not None:
        new_code = _code(option, code, exclude=value)
        if new_code != value.code:
            if VariantOptionValue.objects.filter(value=value).exists():
                raise _conflict(
                    "code_locked",
                    "Bu değeri varyantlar kullanıyor; SKU'lar bozulmasın diye "
                    "kodu değiştirilemez.",
                    "code",
                )
            value.code = new_code
    if hex_given:
        value.hex_code = _hex(option, hex_code)
    if is_active is not None:
        if not isinstance(is_active, bool):
            raise _invalid("is_active", "Evet ya da hayır olmalı.")
        value.is_active = is_active
    value.save()
    after = _value_snapshot(value)
    if after != before:
        audit.record(
            actor,
            audit.Action.OPTION_VALUE_EDITED,
            target=value,
            summary=f"Değer düzenlendi: {option.name} / {value.name}",
            before=before,
            after=after,
        )
    return value


@transaction.atomic
def delete_value(actor: User, value_id: int) -> None:
    """A value in use is refused: deactivate it instead."""
    value = _get_value(value_id)
    usage = value_usage(value)
    if any(usage.values()):
        parts = []
        if usage["variants"]:
            parts.append(f"{usage['variants']} varyant")
        if usage["photos"]:
            parts.append(f"{usage['photos']} fotoğraf")
        raise _conflict(
            "value_in_use",
            f"Bu değeri {' ve '.join(parts)} kullanıyor; silinemez. "
            "Pasif yapabilirsiniz.",
        )
    audit.record(
        actor,
        audit.Action.OPTION_VALUE_DELETED,
        target=value,
        summary=f"Değer silindi: {value.option.name} / {value.name}",
        before=_value_snapshot(value),
    )
    import_sources.forget_value(value.pk)
    value.delete()


@transaction.atomic
def reorder_values(actor: User, option_id: int, ids: list[int]) -> list[OptionValue]:
    """Put the Option's values in the given order; the list must name every one."""
    option = _get_option(option_id)
    values = {v.pk: v for v in option.values.select_for_update()}
    if sorted(ids) != sorted(values):
        raise _invalid("ids", "Sıralama bu seçeneğin tüm değerlerini içermeli.")
    before = [v.pk for v in sorted(values.values(), key=lambda v: v.sort_order)]
    for position, pk in enumerate(ids):
        if values[pk].sort_order != position:
            values[pk].sort_order = position
            values[pk].save(update_fields=["sort_order"])
    if before != ids:
        audit.record(
            actor,
            audit.Action.OPTION_VALUES_REORDERED,
            target=option,
            summary=f"Değerler sıralandı: {option.name}",
            before={"order": before},
            after={"order": ids},
        )
    return [values[pk] for pk in ids]


# --- a Product class's Options ----------------------------------------------


def _picks_snapshot(product_class: ProductClass) -> list[dict]:
    return [
        {"option": c.option.name, "changes_photos": c.changes_photos}
        for c in ClassOption.objects.filter(product_class=product_class)
        .select_related("option")
        .order_by("position")
    ]


def check_picks(picks: list[dict]) -> list[Option]:
    """The Options a class may pick, in order: at most three, each once, no two with
    the same meaning, at most one that changes the Photos."""
    if len(picks) > MAX_CLASS_OPTIONS:
        raise _invalid("options", "En fazla üç seçenek seçilebilir.")
    ids = [p["option_id"] for p in picks]
    if len(set(ids)) != len(ids):
        raise _invalid("options", "Aynı seçenek iki kez seçilemez.")
    found = {o.pk: o for o in Option.objects.filter(pk__in=ids)}
    if len(found) != len(ids):
        raise _invalid("options", "Seçenek bulunamadı.")
    options = [found[pk] for pk in ids]
    meanings = [o.meaning for o in options if o.meaning]
    if len(set(meanings)) != len(meanings):
        raise _invalid("options", "Aynı anlama sahip iki seçenek seçilemez.")
    if sum(1 for p in picks if p.get("changes_photos")) > 1:
        raise _invalid("options", "Yalnızca bir seçenek fotoğrafı değiştirebilir.")
    return options


def set_class_picks(product_class: ProductClass, picks: list[dict]) -> None:
    """Replace the class's Options and mark them the Owner's (the mirror skips them)."""
    options = check_picks(picks)
    ClassOption.objects.filter(product_class=product_class).delete()
    ClassOption.objects.bulk_create(
        ClassOption(
            product_class=product_class,
            option=option,
            position=position,
            changes_photos=bool(pick.get("changes_photos")),
        )
        for position, (option, pick) in enumerate(zip(options, picks, strict=True))
    )
    product_class.profile.options_managed = True
    product_class.profile.save(update_fields=["options_managed"])


@transaction.atomic
def set_class_options(actor: User, class_id: int, picks: list[dict]) -> ProductClass:
    pc = product_classes.get_locked(class_id)
    before = _picks_snapshot(pc)
    if product_classes.product_count(pc.pk):
        raise _conflict(
            "class_options_locked",
            "Bu sınıfta ürün var; seçenekler değiştirilemez.",
            "options",
        )
    set_class_picks(pc, picks)
    after = _picks_snapshot(pc)
    if after != before:
        audit.record(
            actor,
            audit.Action.CLASS_OPTIONS_CHANGED,
            target=pc.profile,
            summary=f"Ürün sınıfı seçenekleri: {pc.name}",
            before={"options": before},
            after={"options": after},
        )
    return pc
