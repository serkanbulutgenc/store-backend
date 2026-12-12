"""The Google Product feed: one entry per Variant of every published Product.

Which Products are in it, and why others are left out, is decided here and nowhere else
(`store-infra#269`); the Dashboard's left-out list reads the same rules.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

from django.conf import settings
from django.utils import timezone
from oscar.apps.catalogue.models import ProductCategory

from store_backend.catalog.models import ClassOption
from store_backend.catalog.models import Option
from store_backend.catalog.models import OptionMeaning
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.services import browse
from store_backend.services import campaign_pricing
from store_backend.services import catalog
from store_backend.services import categories
from store_backend.services import gtin
from store_backend.services import media

if TYPE_CHECKING:
    from decimal import Decimal

NAMESPACE = "http://base.google.com/ns/1.0"
CURRENCY = "TRY"
ADDITIONAL_IMAGES_MAX = 10  # Google takes up to ten
FEED_PATH = "/feeds/google.xml"
SHOP_NAME = "Auraa Giyim"  # the public name, not the legal seller's
MIN_IMAGE_SIDE = 500  # Google's smallest image, enforced from 2027-01-31
TITLE_MAX = 150  # Google's limit; a Product's title may be longer

# A GFM table: a header row, the dashes row, then the rows that follow it.
_TABLE = re.compile(
    r"^(.*\|.*)\n[ \t]*\|?[ \t:]*-[-| \t:]*$\n?((?:.*\|.*(?:\n|$))*)",
    re.MULTILINE,
)


def _table_text(table: re.Match[str]) -> str:
    rows = [table[1], *table[2].splitlines()]
    cells = (row.strip().strip("|").split("|") for row in rows)
    return "".join(", ".join(c.strip() for c in row) + "\n" for row in cells)


_MARKDOWN_RULES = (
    (re.compile(r"<!--.*?-->", re.DOTALL), ""),  # HTML comments
    (re.compile(r"<br\s*/?>", re.IGNORECASE), "\n"),
    (re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(\s[^<>]*)?/?>"), ""),  # HTML tags
    (_TABLE, _table_text),
    (re.compile(r"^[ \t]{0,3}([-*_])([ \t]*\1){2,}[ \t]*$", re.MULTILINE), ""),  # rules
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), ""),  # images
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),  # links keep their text
    (re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE), ""),  # headings
    (re.compile(r"^\s{0,3}>\s?", re.MULTILINE), ""),  # quotes
    (re.compile(r"^\s*[*+]\s+", re.MULTILINE), "- "),  # bullets
    # A mark is formatting only as a pair hugging its text; a lone one is text. An
    # underscore inside a word never is.
    (re.compile(r"(\*\*|~~|`)(?=\S)(.+?)(?<=\S)\1"), r"\2"),
    # A `*` between a word and punctuation ("Not*:") can only close, one between
    # punctuation and a word only open, as in CommonMark.
    (
        re.compile(
            r"\*(?=[^\s*])(?!(?<=\w\*)[^\w\s])(.+?)(?<=[^\s*])\*(?!(?<=[^\w\s]\*)\w)",
        ),
        r"\1",
    ),
    (re.compile(r"(?<!\w)(__|_)(?=\S)(.+?)(?<=\S)\1(?!\w)"), r"\2"),
)


# A backslash before punctuation makes it text. It is set aside, as a private-use
# character, so that no rule reads it as a mark.
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
_SET_ASIDE = 0xE000


def plain_text(markdown: str) -> str:
    """A Description without its Markdown marks, for a feed that takes plain text."""
    text = _ESCAPED.sub(lambda m: chr(_SET_ASIDE + ord(m[1])), markdown)
    for pattern, replacement in _MARKDOWN_RULES:
        text = pattern.sub(replacement, text)
    text = text.translate({_SET_ASIDE + code: code for code in range(128)})
    text = re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _absolute(url: str) -> str:
    if url.startswith(("http://", "https://")):
        return url
    return settings.STOREFRONT_URL.rstrip("/") + url


def _largest_copy(photo: ProductPhoto) -> dict | None:
    return max(photo.derivatives, key=lambda d: d["width"], default=None)


def _is_small(photo: ProductPhoto) -> bool:
    """Whether the copy the feed sends is under Google's smallest size."""
    copy = _largest_copy(photo)
    width = copy["width"] if copy else photo.width
    height = round(photo.height * width / photo.width) if photo.width else 0
    return min(width, height) < MIN_IMAGE_SIDE


def _image_urls(photos: list[ProductPhoto], value_id: int | None) -> list[str]:
    """The largest copy of each ready photo of the Variant's value of the Photo-changing
    Option, then the shared ones; if that value has none and nothing is shared, whatever
    the Product has."""
    ready = [p for p in photos if p.status == ProductPhoto.Status.READY]
    own = [p for p in ready if p.option_value_id in (None, value_id)] or ready
    own.sort(key=lambda p: (p.option_value_id is None, not p.is_primary, p.sort_order))
    urls = []
    for photo in own:
        copy = _largest_copy(photo)
        name = copy["name"] if copy else photo.original
        urls.append(_absolute(media.media_url(name)))
    return urls


def _profiles() -> list[ProductProfile]:
    return list(
        browse.published().select_related("product__product_class__profile", "brand"),
    )


def _is_free(variant: dict, profile: ProductProfile) -> bool:
    return browse.variant_price(variant, profile) <= 0


def _reasons(
    profile: ProductProfile,
    variants: list[dict],
    photos: list[ProductPhoto],
) -> list[str]:
    """Why a published Product is not in the feed; empty when it is."""
    product = profile.product
    checks = (
        ("kept_out", profile.keep_out_of_google),
        ("no_brand", profile.brand_id is None),
        (
            "no_image",
            not any(p.status == ProductPhoto.Status.READY for p in photos),
        ),
        ("no_description", not plain_text(product.description or "")),
        ("no_gender", catalog.gender_for(product) is None),
        ("no_age_group", catalog.age_group_for(product) is None),
        (
            "zero_price",
            bool(variants) and all(_is_free(v, profile) for v in variants),
        ),
    )
    return [reason for reason, missing in checks if missing]


def left_out() -> dict[int, list[str]]:
    """Published Products that are not in the feed, by Product id, with every reason."""
    profiles = _profiles()
    parent_ids = [p.product_id for p in profiles]
    variants = browse.variants_by_product(parent_ids)
    photos = browse.photos_by_product(parent_ids)
    reasons = {
        p.product_id: _reasons(p, variants[p.product_id], photos[p.product_id])
        for p in profiles
    }
    return {pk: why for pk, why in reasons.items() if why}


def _flags(
    profile: ProductProfile,
    variants: list[dict],
    photos: list[ProductPhoto],
) -> list[dict]:
    """Things to look at that do not take the Product out of the feed."""
    free = [v["sku"] for v in variants if _is_free(v, profile)]
    if len(free) == len(variants):
        free = []  # that is a reason, not a flag: the Product is left out
    missing, invalid, unsent = [], [], []
    for v in variants:
        code = v["barcode"]
        if not code:
            missing.append(v["sku"])
            continue
        if not gtin.is_valid_gtin(code):
            invalid.append(v["sku"])
        elif not gtin.google_accepts(code):
            unsent.append(v["sku"])
    small = any(p.status == ProductPhoto.Status.READY and _is_small(p) for p in photos)
    flags = [
        {"code": "zero_price", "skus": free},
        {
            "code": "missing_barcode",
            "skus": missing if profile.brand and not profile.brand.own_brand else [],
        },
        {"code": "invalid_barcode", "skus": invalid},
        {"code": "barcode_not_sent", "skus": unsent},
        {"code": "small_image", "skus": []},
    ]
    return [f for f in flags if f["skus"] or (f["code"] == "small_image" and small)]


def feed_url() -> str:
    return settings.STOREFRONT_URL.rstrip("/") + FEED_PATH


def listing() -> dict:
    """What the Dashboard shows: the feed address and every published Product that is
    left out (with its reasons) or flagged."""
    profiles = _profiles()
    parent_ids = [p.product_id for p in profiles]
    variants = browse.variants_by_product(parent_ids)
    photos = browse.photos_by_product(parent_ids)
    rows = []
    for profile in sorted(profiles, key=lambda p: p.product.title):
        pk = profile.product_id
        reasons = _reasons(profile, variants[pk], photos[pk])
        flags = _flags(profile, variants[pk], photos[pk])
        if reasons or flags:
            rows.append(
                {
                    "id": pk,
                    "title": profile.product.title,
                    "left_out": bool(reasons),
                    "reasons": reasons,
                    "flags": flags,
                },
            )
    return {"feed_url": feed_url(), "products": rows}


def _price(amount: Decimal) -> str:
    return f"{amount:.2f} {CURRENCY}"


def _title(name: str, details: list[str]) -> str:
    """\"Name - Colour, Size\": the colour and size values the Variant has."""
    suffix = f" - {', '.join(details)}" if details else ""
    room = TITLE_MAX - len(suffix)
    if len(name) > room:
        # The word that does not fit goes whole; colour and size are never cut.
        name = name[: room + 1].rsplit(" ", 1)[0][:room].rstrip()
    return name + suffix


def _colour_and_size(variant: dict, meanings: dict[int, str]) -> dict[str, str]:
    """The names of the Variant's values of the colour and size Options; a Variant
    without one (a one-size Product has no size Option) sends nothing for it."""
    found: dict[str, str] = {}
    for option_id, value in variant["option_values"].items():
        meaning = meanings.get(option_id)
        if meaning == OptionMeaning.COLOUR:
            found["color"] = value.name
        elif meaning == OptionMeaning.SIZE:
            found["size"] = value.name
    return found


def _sale_fields(
    variant: dict,
    profile: ProductProfile,
    winner: campaign_pricing.Winner | None,
) -> dict[str, str]:
    """The sale price while a Campaign runs. Google wants a start and an end for its
    dates; without both, the sale price simply applies."""
    if not profile.campaign_pct:
        return {}
    fields = {"sale_price": _price(browse.variant_price(variant, profile))}
    if winner and winner.starts_at and winner.ends_at:
        fields["sale_price_effective_date"] = "/".join(
            timezone.localtime(moment).strftime("%Y-%m-%dT%H:%M%z")
            for moment in (winner.starts_at, winner.ends_at)
        )
    return fields


def entries() -> list[dict[str, str | list[str]]]:
    profiles = _profiles()
    parent_ids = [p.product_id for p in profiles]
    variants = browse.variants_by_product(parent_ids, with_options=True)
    photos = browse.photos_by_product(parent_ids)
    profiles = [
        p
        for p in profiles
        if not _reasons(p, variants[p.product_id], photos[p.product_id])
    ]
    google = categories.google_category_choices()
    category_of = {
        pc.product_id: pc.category
        for pc in ProductCategory.objects.filter(product_id__in=parent_ids)
        .select_related("category")
        .order_by("-pk")
    }
    on_sale = [p.product_id for p in profiles if p.campaign_pct]
    campaigns = campaign_pricing.winners(on_sale) if on_sale else {}
    meanings = dict(Option.objects.values_list("pk", "meaning"))
    photo_option = dict(
        ClassOption.objects.filter(changes_photos=True).values_list(
            "product_class_id",
            "option_id",
        ),
    )
    rows: list[dict[str, str | list[str]]] = []
    for profile in profiles:
        product = profile.product
        found = (
            categories.google_category_for(category_of[product.pk], google)
            if product.pk in category_of
            else None
        )
        for v in variants[product.pk]:
            if _is_free(v, profile):
                continue
            shown = _colour_and_size(v, meanings)
            row = {
                "id": v["feed_id"],
                "item_group_id": catalog.feed_group_id(product.pk),
                "title": _title(
                    product.title,
                    [shown[k] for k in ("color", "size") if k in shown],
                ),
                "description": plain_text(product.description or ""),
                "link": _absolute(
                    catalog.variant_path(profile.slug, browse.option_pairs(v)),
                ),
                "price": _price(browse.variant_shelf(v, profile)),
                "availability": "in_stock" if v["available"] > 0 else "out_of_stock",
                "condition": "new",
                **shown,
            }
            row.update(_sale_fields(v, profile, campaigns.get(product.pk)))
            if sendable := gtin.google_value(v["barcode"]):
                row["gtin"] = sendable
            else:
                row["identifier_exists"] = "no"
            photo_value = v["option_values"].get(
                photo_option.get(product.product_class_id),
            )
            images = _image_urls(
                photos[product.pk],
                photo_value.pk if photo_value else None,
            )
            row["image_link"] = images[0]
            if extra := images[1 : 1 + ADDITIONAL_IMAGES_MAX]:
                row["additional_image_link"] = extra
            if profile.brand_id:
                row["brand"] = profile.brand.name
            if gender := catalog.gender_for(product):
                row["gender"] = gender
            if age_group := catalog.age_group_for(product):
                row["age_group"] = age_group
            if found:
                row["google_product_category"] = str(found[0])
            rows.append(row)
    return rows


# Control characters XML 1.0 cannot carry in any form; one would void the whole file.
_XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _element(name: str, value: str | list[str]) -> str:
    values = value if isinstance(value, list) else [value]
    return "".join(
        f"<g:{name}>{escape(_XML_FORBIDDEN.sub('', v))}</g:{name}>" for v in values
    )


def render(rows: list[dict[str, str | list[str]]]) -> str:
    body = "".join(
        "<item>" + "".join(_element(n, v) for n, v in row.items()) + "</item>"
        for row in rows
    )
    channel = (
        f"<title>{SHOP_NAME}</title>"
        f"<link>{escape(settings.STOREFRONT_URL.rstrip('/'))}</link>"
        f"<description>{SHOP_NAME} ürün akışı</description>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<rss version="2.0" xmlns:g="{NAMESPACE}">'
        f"<channel>{channel}{body}</channel></rss>"
    )
