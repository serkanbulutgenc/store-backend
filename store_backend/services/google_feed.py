"""The Google Product feed: one entry per Variant of every published Product.

Which Products are in it, and why others are left out, is decided here and nowhere else
(`store-infra#269`); the Dashboard's left-out list reads the same rules.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

from django.conf import settings
from oscar.apps.catalogue.models import ProductCategory

from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductProfile
from store_backend.catalog.sizes import ONE_SIZE_LABEL
from store_backend.services import browse
from store_backend.services import catalog
from store_backend.services import categories
from store_backend.services import gtin
from store_backend.services import media

if TYPE_CHECKING:
    from decimal import Decimal

NAMESPACE = "http://base.google.com/ns/1.0"
ONE_SIZE = "one_size"
CURRENCY = "TRY"
ADDITIONAL_IMAGES_MAX = 10  # Google takes up to ten
FEED_PATH = "/feeds/google.xml"
MIN_IMAGE_SIDE = 500  # Google's smallest image, enforced from 2027-01-31
TITLE_MAX = 150  # Google's limit; a Product's title may be longer

_MARKDOWN_RULES = (
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), ""),  # images
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),  # links keep their text
    (re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE), ""),  # headings
    (re.compile(r"^\s{0,3}>\s?", re.MULTILINE), ""),  # quotes
    (re.compile(r"^\s*[*+]\s+", re.MULTILINE), "- "),  # bullets
    (re.compile(r"(\*\*|__|\*|_|`)"), ""),  # emphasis and code
)


def plain_text(markdown: str) -> str:
    """A Description without its Markdown marks, for a feed that takes plain text."""
    text = markdown
    for pattern, replacement in _MARKDOWN_RULES:
        text = pattern.sub(replacement, text)
    return text.strip()


def _absolute(url: str) -> str:
    if url.startswith(("http://", "https://")):
        return url
    return settings.STOREFRONT_URL.rstrip("/") + url


def _image_urls(photos: list[ProductPhoto], colour_id: int) -> list[str]:
    """The largest copy of each ready photo of this colour, then the shared ones; if
    the colour has none and nothing is shared, whatever the Product has."""
    ready = [p for p in photos if p.status == ProductPhoto.Status.READY]
    own = [p for p in ready if p.colour_id in (None, colour_id)] or ready
    own.sort(key=lambda p: (p.colour_id is None, not p.is_primary, p.sort_order))
    urls = []
    for photo in own:
        sizes = sorted(photo.derivatives, key=lambda d: d["width"], reverse=True)
        name = sizes[0]["name"] if sizes else photo.original
        urls.append(_absolute(media.media_url(name)))
    return urls


def _profiles() -> list[ProductProfile]:
    return list(
        browse.published().select_related("product__product_class__profile", "brand"),
    )


def _reasons(profile: ProductProfile, photos: list[ProductPhoto]) -> list[str]:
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
    )
    return [reason for reason, missing in checks if missing]


def left_out() -> dict[int, list[str]]:
    """Published Products that are not in the feed, by Product id, with every reason."""
    profiles = _profiles()
    photos = browse.photos_by_product([p.product_id for p in profiles])
    reasons = {p.product_id: _reasons(p, photos[p.product_id]) for p in profiles}
    return {pk: why for pk, why in reasons.items() if why}


def _flags(
    profile: ProductProfile,
    variants: list[dict],
    photos: list[ProductPhoto],
) -> list[dict]:
    """Things to look at that do not take the Product out of the feed."""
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
    small = any(
        p.status == ProductPhoto.Status.READY
        and min(p.width, p.height) < MIN_IMAGE_SIDE
        for p in photos
    )
    flags = [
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
        reasons = _reasons(profile, photos[pk])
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


def entries() -> list[dict[str, str | list[str]]]:
    profiles = _profiles()
    parent_ids = [p.product_id for p in profiles]
    variants = browse.variants_by_product(parent_ids)
    photos = browse.photos_by_product(parent_ids)
    profiles = [p for p in profiles if not _reasons(p, photos[p.product_id])]
    google = categories.google_category_choices()
    category_of = {
        pc.product_id: pc.category
        for pc in ProductCategory.objects.filter(product_id__in=parent_ids)
        .select_related("category")
        .order_by("-pk")
    }
    rows: list[dict[str, str | list[str]]] = []
    for profile in profiles:
        product = profile.product
        found = (
            categories.google_category_for(category_of[product.pk], google)
            if product.pk in category_of
            else None
        )
        for v in variants[product.pk]:
            row = {
                "id": v["feed_id"],
                "item_group_id": catalog.feed_group_id(product.pk),
                "title": product.title[:TITLE_MAX],
                "description": plain_text(product.description or ""),
                "link": _absolute(
                    catalog.variant_path(profile.slug, v["colour"].pk, v["size"]),
                ),
                "price": _price(browse.variant_shelf(v, profile)),
                "availability": "in_stock" if v["available"] > 0 else "out_of_stock",
                "condition": "new",
                "color": v["colour"].name,
                "size": ONE_SIZE if v["size"] == ONE_SIZE_LABEL else v["size"],
            }
            if profile.campaign_pct:
                row["sale_price"] = _price(browse.variant_price(v, profile))
            if sendable := gtin.google_value(v["barcode"]):
                row["gtin"] = sendable
            else:
                row["identifier_exists"] = "no"
            images = _image_urls(photos[product.pk], v["colour"].pk)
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
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<rss version="2.0" xmlns:g="{NAMESPACE}"><channel>{body}</channel></rss>'
    )
