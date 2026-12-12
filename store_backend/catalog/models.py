"""Store-specific catalog data, kept beside Oscar's catalogue models.

Oscar owns Product, Category, ProductClass and StockRecord (the basket and order
engine need them). A Product here is an Oscar *parent* Product; each Variant is an
Oscar *child* Product with a stock record. The models below hang the store's own
fields off them one-to-one, so Oscar's tables are never forked.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.core.validators import MaxValueValidator
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from oscar.apps.catalogue.models import Category
from oscar.apps.catalogue.models import Product

from store_backend.catalog.sizes import SizeScheme
from store_backend.staff.models import ApprovalFields
from store_backend.staff.models import ApprovalStatus

DEFAULT_LOW_STOCK_THRESHOLD = 2


def money_field(**kwargs) -> models.DecimalField:
    return models.DecimalField(max_digits=10, decimal_places=2, **kwargs)


class Gender(models.TextChoices):
    """Who a Product is for. Fixed values the Product feed reads (ADR 0017)."""

    MALE = "male", "Male"
    FEMALE = "female", "Female"
    UNISEX = "unisex", "Unisex"


class AgeGroup(models.TextChoices):
    NEWBORN = "newborn", "Newborn"
    INFANT = "infant", "Infant"
    TODDLER = "toddler", "Toddler"
    KIDS = "kids", "Kids"
    ADULT = "adult", "Adult"


class ProductClassProfile(models.Model):
    """What a Product class fixes: size scheme, default KDV rate, hygiene flag."""

    product_class = models.OneToOneField(
        "catalogue.ProductClass",
        on_delete=models.CASCADE,
        related_name="profile",
    )
    size_scheme = models.CharField(
        max_length=16,
        choices=[(s.value, s.value) for s in SizeScheme],
    )
    default_kdv_rate = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        validators=[MinValueValidator(Decimal(0)), MaxValueValidator(Decimal(100))],
        help_text="Percent, e.g. 10.00 or 20.00.",
    )
    is_hygiene = models.BooleanField(
        default=False,
        help_text="Not returnable once opened.",
    )
    default_desi = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
        help_text="Carrier size of one item of this class, in desi.",
    )
    size_guide = models.TextField(
        blank=True,
        help_text="Markdown measuring reference shown beside the size picker.",
    )
    default_gender = models.CharField(max_length=8, choices=Gender, blank=True)
    default_age_group = models.CharField(max_length=8, choices=AgeGroup, blank=True)
    # The Owner has picked this class's Options: the Colour and size mirror
    # (services/options.py) no longer adds or swaps them (store-infra#353).
    options_managed = models.BooleanField(default=False)

    def __str__(self) -> str:
        return str(self.product_class)


class Colour(models.Model):
    """An entry in the Owner-managed shared colour list."""

    name = models.CharField(max_length=64, unique=True)
    code = models.CharField(
        max_length=3,
        unique=True,
        help_text="Three letters used in SKUs.",
    )
    hex_code = models.CharField(max_length=7, help_text="Swatch, e.g. #C0392B.")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Brand(models.Model):
    name = models.CharField(max_length=128, unique=True)
    # The shop's own label: its Variants need no barcode.
    own_brand = models.BooleanField(default=False, db_default=False)
    # Optional logo, stored like a Category image (`CategoryProfile.ImageStatus`).
    logo_original = models.CharField(max_length=255, blank=True)
    logo_width = models.PositiveIntegerField(default=0)
    logo_height = models.PositiveIntegerField(default=0)
    logo_status = models.CharField(max_length=16, blank=True, default="")
    logo_derivatives = models.JSONField(default=list, blank=True)
    logo_error = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def logo_file_names(self) -> list[str]:
        if not self.logo_original:
            return []
        return [self.logo_original, *(d["name"] for d in self.logo_derivatives)]

    def logo_url(self) -> str | None:
        """The smallest derivative, once the logo is ready; None before that."""
        if self.logo_status != "ready" or not self.logo_derivatives:
            return None
        from store_backend.services.media import media_url  # noqa: PLC0415

        return media_url(self.logo_derivatives[0]["name"])


class ProductStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    PUBLISHED = "published", "Published"
    ARCHIVED = "archived", "Archived"


class ProductProfile(models.Model):
    product = models.OneToOneField(
        Product,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    slug = models.SlugField(max_length=255, unique=True)
    status = models.CharField(
        max_length=16,
        choices=ProductStatus,
        default=ProductStatus.DRAFT,
    )
    brand = models.ForeignKey(
        Brand,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    cost_price = money_field(null=True, blank=True)
    shelf_price = money_field(help_text="KDV-inclusive, TRY.")
    old_price = money_field(null=True, blank=True)
    kdv_rate = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Overrides the Product class default (accessories).",
    )
    low_stock_threshold = models.PositiveIntegerField(
        default=DEFAULT_LOW_STOCK_THRESHOLD,
    )
    size_guide = models.TextField(
        blank=True,
        help_text="Overrides the Product class Size guide; empty uses the class's.",
    )
    fit_note = models.CharField(max_length=120, blank=True)
    desi = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Overrides the Product class default desi.",
    )
    # Empty follows the Product class default.
    gender = models.CharField(max_length=8, choices=Gender, blank=True)
    age_group = models.CharField(max_length=8, choices=AgeGroup, blank=True)
    # The Owner or Staff keeps the Product out of the Google Product feed.
    keep_out_of_google = models.BooleanField(default=False)
    # Storefront search; maintained only by `services.search.reindex`.
    search_text = models.TextField(blank=True, editable=False)
    search_vector = SearchVectorField(null=True, editable=False)

    class Meta:
        indexes = [
            GinIndex(fields=["search_vector"], name="catalog_search_vector_gin"),
            GinIndex(
                fields=["search_text"],
                name="catalog_search_text_trgm",
                opclasses=["gin_trgm_ops"],
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(shelf_price__gte=0),
                name="catalog_shelf_price_gte_0",
            ),
            models.CheckConstraint(
                condition=Q(old_price__isnull=True)
                | Q(old_price__gt=models.F("shelf_price")),
                name="catalog_old_price_above_shelf",
            ),
        ]

    def __str__(self) -> str:
        return self.product.title


class SlugRedirect(models.Model):
    """An old Product slug that now points at its Product."""

    old_slug = models.SlugField(max_length=255, unique=True)
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="slug_redirects",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.old_slug} -> {self.product_id}"


def new_feed_id() -> str:
    """A Product feed ID: random, so it can never collide with or reuse another."""
    return uuid.uuid4().hex


class VariantProfile(models.Model):
    """Colour x size of one Variant (an Oscar child Product)."""

    product = models.OneToOneField(
        Product,
        on_delete=models.CASCADE,
        related_name="variant_profile",
    )
    parent = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="+",
        help_text="The Product.",
    )
    # Until the old columns go (store-infra#356): only an import still writes them, and
    # the editor fills them only when the class has a colour or size Option.
    colour = models.ForeignKey(
        Colour,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    size = models.CharField(max_length=16, blank=True)
    sku = models.CharField(max_length=64, unique=True)
    # The Variant's ID in the Product feed: set once, never edited (ADR 0016).
    feed_id = models.CharField(
        max_length=32,
        unique=True,
        editable=False,
        default=new_feed_id,
    )
    barcode = models.CharField(max_length=64, null=True, blank=True, unique=True)
    price_override = money_field(null=True, blank=True, help_text="KDV-inclusive.")

    def __str__(self) -> str:
        return self.sku


class OptionMeaning(models.TextChoices):
    """What the feed, swatches and Size guide read; names are free text (ADR 0018)."""

    COLOUR = "colour", "Colour"
    SIZE = "size", "Size"
    MATERIAL = "material", "Material"
    PATTERN = "pattern", "Pattern"


class Option(models.Model):
    """A way Variants differ, shared by the whole store: Renk, Beden, Numara."""

    name = models.CharField(max_length=64)
    meaning = models.CharField(max_length=16, choices=OptionMeaning, blank=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(Lower("name"), name="catalog_option_name"),
        ]

    def __str__(self) -> str:
        return self.name


class OptionValue(models.Model):
    """One entry of an Option, such as Kırmızı or M."""

    option = models.ForeignKey(Option, on_delete=models.CASCADE, related_name="values")
    name = models.CharField(max_length=64)
    code = models.CharField(max_length=16, help_text="Joined into SKUs.")
    hex_code = models.CharField(
        max_length=7,
        blank=True,
        help_text="Swatch of a colour Option.",
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "pk"]
        constraints = [
            models.UniqueConstraint(
                "option",
                Lower("name"),
                name="catalog_option_value_name",
            ),
            models.UniqueConstraint("option", "code", name="catalog_option_value_code"),
        ]

    def __str__(self) -> str:
        return self.name


class ClassOption(models.Model):
    """One of the zero to three Options a Product class picks, in order."""

    product_class = models.ForeignKey(
        "catalogue.ProductClass",
        on_delete=models.CASCADE,
        related_name="class_options",
    )
    option = models.ForeignKey(
        Option,
        on_delete=models.PROTECT,
        related_name="class_options",
    )
    position = models.PositiveSmallIntegerField()
    changes_photos = models.BooleanField(default=False)

    class Meta:
        ordering = ["product_class", "position"]
        constraints = [
            models.UniqueConstraint(
                "product_class",
                "option",
                name="catalog_class_option_once",
            ),
            models.UniqueConstraint(
                "product_class",
                "position",
                name="catalog_class_option_position",
            ),
            models.CheckConstraint(
                condition=Q(position__lt=3),
                name="catalog_class_option_max_three",
            ),
            models.UniqueConstraint(
                "product_class",
                condition=Q(changes_photos=True),
                name="catalog_class_one_photo_option",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.product_class}: {self.option}"


class VariantOptionValue(models.Model):
    """A Variant's value for one Option; one per Option of its class."""

    variant = models.ForeignKey(
        VariantProfile,
        on_delete=models.CASCADE,
        related_name="option_values",
    )
    option = models.ForeignKey(Option, on_delete=models.PROTECT, related_name="+")
    value = models.ForeignKey(
        OptionValue,
        on_delete=models.PROTECT,
        related_name="variant_values",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                "variant",
                "option",
                name="catalog_variant_option_once",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.variant_id} {self.value}"


class ProductPhoto(models.Model):
    """A photo of a Product, optionally tagged with a Colour.

    Colour-less images are shared by every colour. The original upload is kept as
    is; WebP derivatives are made by a background job. Files are named by us (a UUID
    for the original, a content hash for derivatives), never by the uploader.
    """

    class Status(models.TextChoices):
        PROCESSING = "processing", "Processing"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"

    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="photos",
    )
    colour = models.ForeignKey(
        Colour,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # The same tag on the new tables (store-infra#347): a value of the Photo-changing
    # Option. `colour` goes once nothing reads it.
    option_value = models.ForeignKey(
        "OptionValue",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    sort_order = models.PositiveIntegerField(default=0)
    is_primary = models.BooleanField(default=False)
    alt_text = models.CharField(
        max_length=255,
        blank=True,
        help_text="Empty means product name and the value it shows.",
    )
    original = models.CharField(max_length=255, help_text="Storage name.")
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PROCESSING,
    )
    derivatives = models.JSONField(
        default=list,
        blank=True,
        help_text='[{"width": 400, "name": "<storage name>"}, ...]',
    )
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["product"],
                condition=Q(is_primary=True),
                name="catalog_one_primary_photo",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.product_id}:{self.original}"

    @property
    def effective_alt_text(self) -> str:
        if self.alt_text:
            return self.alt_text
        parts = [self.product.title]
        if self.option_value is not None:
            parts.append(self.option_value.name)
        elif self.colour is not None:
            parts.append(self.colour.name)
        return " ".join(parts)

    def file_names(self) -> list[str]:
        return [self.original, *(d["name"] for d in self.derivatives)]

    def derivative_urls(self) -> list[dict]:
        from store_backend.services.media import media_url  # noqa: PLC0415

        return [
            {"width": d["width"], "url": media_url(d["name"])} for d in self.derivatives
        ]


class CategoryProfile(models.Model):
    """What the store adds to an Oscar Category: copy, image, SEO, order, visibility.

    Created with the Category (see signals). The image uses the same pipeline and
    derivative sizes as product photos; it lives here as columns, not a table, since a
    Category has at most one.
    """

    class ImageStatus(models.TextChoices):
        NONE = "", "None"
        PROCESSING = "processing", "Processing"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"

    category = models.OneToOneField(
        Category,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    description = models.TextField(blank=True)
    seo_title = models.CharField(max_length=70, blank=True)
    seo_description = models.CharField(max_length=160, blank=True)
    sort_order = models.PositiveIntegerField(
        default=0,
        help_text="Position among siblings; ties fall back to the name.",
    )
    is_hidden = models.BooleanField(
        default=False,
        help_text="Hides the Category and its subtree from the Storefront.",
    )
    show_on_home = models.BooleanField(
        default=False,
        help_text="The Owner's pick for the homepage's Categories row.",
    )
    home_order = models.PositiveIntegerField(
        default=0,
        help_text="Position in the homepage row; ties fall back to the name.",
    )
    google_category_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Google's product category ID; subcategories without their own "
        "take the nearest ancestor's.",
    )
    image_original = models.CharField(max_length=255, blank=True)
    image_width = models.PositiveIntegerField(default=0)
    image_height = models.PositiveIntegerField(default=0)
    image_status = models.CharField(
        max_length=16,
        choices=ImageStatus.choices,
        blank=True,
        default="",
    )
    image_derivatives = models.JSONField(default=list, blank=True)
    image_alt = models.CharField(max_length=255, blank=True)
    image_error = models.TextField(blank=True)

    def __str__(self) -> str:
        return str(self.category)

    def image_file_names(self) -> list[str]:
        if not self.image_original:
            return []
        return [self.image_original, *(d["name"] for d in self.image_derivatives)]

    def image_derivative_urls(self) -> list[dict]:
        from store_backend.services.media import media_url  # noqa: PLC0415

        return [
            {"width": d["width"], "url": media_url(d["name"])}
            for d in self.image_derivatives
        ]


class PendingFileRemoval(models.Model):
    """A stored file waiting out the grace period before it is deleted from disk."""

    name = models.CharField(max_length=255)
    remove_after = models.DateTimeField(db_index=True)

    def __str__(self) -> str:
        return self.name


class AttributeKind(models.TextChoices):
    TEXT = "text", "Metin"
    OPTION = "option", "Seçenek listesi"


class Attribute(models.Model):
    """A descriptive property of a Product class, such as Kumaş or Sezon.

    The Owner defines it; Staff fill in its values on each Product. Our own model, not
    Oscar's `ProductAttribute` (ADR 0003). `kind` and `is_multiple` are fixed when the
    attribute is created, because changing them would orphan the stored values.
    """

    product_class = models.ForeignKey(
        "catalogue.ProductClass",
        on_delete=models.CASCADE,
        related_name="spec_attributes",
    )
    name = models.CharField(max_length=64)
    kind = models.CharField(max_length=8, choices=AttributeKind)
    is_multiple = models.BooleanField(
        default=False,
        help_text="A Product may pick several options (option lists only).",
    )
    is_filterable = models.BooleanField(
        default=False,
        help_text="Shown as a filter on category and search pages (option lists only).",
    )
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "pk"]
        constraints = [
            models.UniqueConstraint(
                "product_class",
                Lower("name"),
                name="catalog_attribute_name_per_class",
            ),
            models.CheckConstraint(
                condition=Q(kind="option") | Q(is_multiple=False, is_filterable=False),
                name="catalog_attribute_text_is_plain",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.product_class}: {self.name}"


class AttributeOption(models.Model):
    """One choice of an option-list Attribute. Never shared between attributes."""

    attribute = models.ForeignKey(
        Attribute,
        on_delete=models.CASCADE,
        related_name="options",
    )
    label = models.CharField(max_length=64)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "pk"]
        constraints = [
            models.UniqueConstraint(
                "attribute",
                Lower("label"),
                name="catalog_option_label_per_attribute",
            ),
        ]

    def __str__(self) -> str:
        return self.label


class AttributeValue(models.Model):
    """A Product's value for one Attribute: free text, or one row per chosen option."""

    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="spec_values",
    )
    attribute = models.ForeignKey(
        Attribute,
        on_delete=models.CASCADE,
        related_name="values",
    )
    option = models.ForeignKey(
        AttributeOption,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="values",
    )
    text = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                "product",
                "attribute",
                condition=Q(option__isnull=True),
                name="catalog_value_one_text_per_attribute",
            ),
            models.UniqueConstraint(
                "product",
                "attribute",
                "option",
                condition=Q(option__isnull=False),
                name="catalog_value_one_row_per_option",
            ),
            models.CheckConstraint(
                condition=Q(option__isnull=True) | Q(text=""),
                name="catalog_value_option_has_no_text",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.product_id} {self.attribute_id}"


class CollectionStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    PENDING = "pending_approval", "Pending approval"
    PUBLISHED = "published", "Published"
    UNPUBLISHED = "unpublished", "Unpublished"


class Collection(models.Model):
    """A named, hand-picked and hand-ordered list of Products shown on the Storefront
    (see GLOSSARY.md). Flat, unlike the Category tree; a Product can be in many."""

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    description = models.CharField(max_length=500, blank=True)
    status = models.CharField(
        max_length=16,
        choices=CollectionStatus,
        default=CollectionStatus.DRAFT,
    )
    published_at = models.DateTimeField(null=True, blank=True)
    # Set while pending approval; kept after a rejection so the submitter sees why.
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    products = models.ManyToManyField(
        Product,
        through="CollectionProduct",
        related_name="+",
    )
    # The cover image: same pipeline and derivative sizes as a Category's, kept as
    # columns because a Collection has at most one. Not part of a pending change: only
    # the Owner changes it on a published Collection.
    image_original = models.CharField(max_length=255, blank=True)
    image_width = models.PositiveIntegerField(default=0)
    image_height = models.PositiveIntegerField(default=0)
    image_status = models.CharField(
        max_length=16,
        choices=CategoryProfile.ImageStatus.choices,
        blank=True,
        default="",
    )
    image_derivatives = models.JSONField(default=list, blank=True)
    image_alt = models.CharField(max_length=255, blank=True)
    image_error = models.TextField(blank=True)

    class Meta:
        ordering = ["name", "pk"]

    def __str__(self) -> str:
        return self.name

    def image_file_names(self) -> list[str]:
        if not self.image_original:
            return []
        return [self.image_original, *(d["name"] for d in self.image_derivatives)]

    def image_derivative_urls(self) -> list[dict]:
        from store_backend.services.media import media_url  # noqa: PLC0415

        return [
            {"width": d["width"], "url": media_url(d["name"])}
            for d in self.image_derivatives
        ]


class CollectionSlugRedirect(models.Model):
    """An old Collection slug that now points at its Collection."""

    old_slug = models.SlugField(max_length=200, unique=True)
    collection = models.ForeignKey(
        Collection,
        on_delete=models.CASCADE,
        related_name="slug_redirects",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.old_slug} -> {self.collection_id}"


class CollectionChange(models.Model):
    """A Staff edit to a published Collection, held until the Owner approves it
    (ADR 0008). At most one per Collection; the live Collection stays as it is."""

    collection = models.OneToOneField(
        Collection,
        on_delete=models.CASCADE,
        related_name="pending_change",
    )
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200)
    description = models.CharField(max_length=500, blank=True)
    product_ids = models.JSONField(default=list)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"change of {self.collection_id}"


class CollectionProduct(models.Model):
    """A Product's place in a Collection. Deleting a Product just drops its places."""

    collection = models.ForeignKey(
        Collection,
        on_delete=models.CASCADE,
        related_name="places",
    )
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="+")
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "pk"]
        constraints = [
            models.UniqueConstraint(
                "collection",
                "product",
                name="catalog_collection_product_once",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.collection_id}:{self.product_id}"


class Campaign(models.Model):
    """An automatic, code-free percentage discount the Owner sets on chosen Products,
    Categories or Collections (see GLOSSARY.md and ADR 0009). Only the rule is stored;
    the Campaign price is computed from it on every read."""

    name = models.CharField(
        max_length=200,
        help_text="Internal; Shoppers never see it.",
    )
    percentage = models.DecimalField(max_digits=5, decimal_places=2)
    # The schedule applies the Campaign by itself; `is_active` is the manual switch
    # that stops it whatever the schedule says.
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    include_subcategories = models.BooleanField(default=False)
    # Reaches every Product, including ones added later. The listed targets below are
    # then ignored (but kept, so switching this off restores them).
    whole_store = models.BooleanField(default=False)
    products = models.ManyToManyField(Product, related_name="+", blank=True)
    categories = models.ManyToManyField(Category, related_name="+", blank=True)
    collections = models.ManyToManyField(Collection, related_name="+", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(percentage__gte=1) & Q(percentage__lte=99),
                name="catalog_campaign_percentage_1_99",
            ),
            models.CheckConstraint(
                condition=Q(starts_at__isnull=True)
                | Q(ends_at__isnull=True)
                | Q(ends_at__gt=models.F("starts_at")),
                name="catalog_campaign_ends_after_start",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class BasketCampaign(models.Model):
    """An automatic, code-free offer on the whole basket (GLOSSARY.md, ADR 0011).

    Once the items reach `minimum_amount` it takes a fixed TL amount or a percentage
    off, or waives the shipping fee. A separate kind from `Campaign`, which prices
    items. Only the rule is stored; the quote decides per basket, and the Order
    freezes what was applied."""

    class Benefit(models.TextChoices):
        FIXED = "fixed", "TL off"
        PERCENTAGE = "percentage", "Percentage off"
        FREE_SHIPPING = "free_shipping", "Free shipping"

    name = models.CharField(
        max_length=200,
        help_text="Internal; Shoppers see a label built from the rule.",
    )
    minimum_amount = models.DecimalField(max_digits=10, decimal_places=2)
    benefit = models.CharField(max_length=20, choices=Benefit.choices)
    # TL for `fixed`, percent for `percentage`, empty for `free_shipping`.
    value = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(minimum_amount__gt=0),
                name="catalog_basketcampaign_minimum_positive",
            ),
            models.CheckConstraint(
                condition=(
                    Q(benefit="free_shipping", value__isnull=True)
                    | Q(benefit="fixed", value__gt=0)
                    | Q(benefit="percentage", value__gte=1, value__lte=99)
                ),
                name="catalog_basketcampaign_benefit_value",
            ),
            models.CheckConstraint(
                condition=Q(starts_at__isnull=True)
                | Q(ends_at__isnull=True)
                | Q(ends_at__gt=models.F("starts_at")),
                name="catalog_basketcampaign_ends_after_start",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class CampaignPage(ApprovalFields):
    """The editorial side of a Campaign: a page with a cover and a markdown text that
    Staff draft and the Owner publishes (phase 4, section 3). It may link to one
    discount `Campaign`, which stays an Owner-only price rule and is not changed by
    this. The content fields are staged by the approval rule; the cover image and the
    link are not part of a pending change."""

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    description = models.TextField(
        blank=True,
        help_text="Markdown, kept as written; the Storefront renderer sanitises it.",
    )
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    campaign = models.ForeignKey(
        Campaign,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    image_original = models.CharField(max_length=255, blank=True)
    image_width = models.PositiveIntegerField(default=0)
    image_height = models.PositiveIntegerField(default=0)
    image_status = models.CharField(
        max_length=16,
        choices=CategoryProfile.ImageStatus.choices,
        blank=True,
        default="",
    )
    image_derivatives = models.JSONField(default=list, blank=True)
    image_alt = models.CharField(max_length=255, blank=True)
    image_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(starts_at__isnull=True)
                | Q(ends_at__isnull=True)
                | Q(ends_at__gt=models.F("starts_at")),
                name="catalog_campaignpage_ends_after_start",
            ),
        ]

    def __str__(self) -> str:
        return self.title

    def image_file_names(self) -> list[str]:
        if not self.image_original:
            return []
        return [self.image_original, *(d["name"] for d in self.image_derivatives)]

    def image_derivative_urls(self) -> list[dict]:
        from store_backend.services.media import media_url  # noqa: PLC0415

        return [
            {"width": d["width"], "url": media_url(d["name"])}
            for d in self.image_derivatives
        ]


class CampaignPageSlugRedirect(models.Model):
    """An old Campaign page slug that now points at its page."""

    old_slug = models.SlugField(max_length=200, unique=True)
    page = models.ForeignKey(
        CampaignPage,
        on_delete=models.CASCADE,
        related_name="slug_redirects",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.old_slug} -> {self.page_id}"


class Banner(ApprovalFields):
    """A promotion in one fixed Storefront slot (phase 4, section 4): an image (plus an
    optional mobile image) with alt text, or a message for the announcement bar. Staff
    draft and the Owner approves the slot and content. The images are not staged by
    the approval rule: Staff change them on a draft only, the Owner any time."""

    class Slot(models.TextChoices):
        ANNOUNCEMENT = "announcement", "Announcement bar"
        CATEGORY_TOP = "category_top", "Category page top"
        # Images that belong to one Homepage section, uploaded in the Vitrin editor
        # (store-infra#168). Never listed with the Slots and never public by itself.
        LAYOUT = "layout", "Homepage section image"

    slot = models.CharField(max_length=16, choices=Slot.choices)
    message = models.CharField(max_length=200, blank=True)
    link = models.CharField(max_length=500, blank=True)
    position = models.PositiveIntegerField(default=0)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    # Only for the category slot: the banner shows on that Category's page. Empty
    # means every Category page. Deleting the Category deletes its banners.
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="+",
    )
    image_alt = models.CharField(max_length=255, blank=True)
    image_original = models.CharField(max_length=255, blank=True)
    image_width = models.PositiveIntegerField(default=0)
    image_height = models.PositiveIntegerField(default=0)
    image_status = models.CharField(
        max_length=16,
        choices=CategoryProfile.ImageStatus.choices,
        blank=True,
        default="",
    )
    image_derivatives = models.JSONField(default=list, blank=True)
    image_error = models.TextField(blank=True)
    mobile_original = models.CharField(max_length=255, blank=True)
    mobile_width = models.PositiveIntegerField(default=0)
    mobile_height = models.PositiveIntegerField(default=0)
    mobile_status = models.CharField(
        max_length=16,
        choices=CategoryProfile.ImageStatus.choices,
        blank=True,
        default="",
    )
    mobile_derivatives = models.JSONField(default=list, blank=True)
    mobile_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["slot", "position", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(starts_at__isnull=True)
                | Q(ends_at__isnull=True)
                | Q(ends_at__gt=models.F("starts_at")),
                name="catalog_banner_ends_after_start",
            ),
        ]

    def __str__(self) -> str:
        return self.message or f"{self.slot} #{self.pk}"

    def image_file_names(self, which: str = "image") -> list[str]:
        """Files of one image: `image` or `mobile`."""
        prefix = "image_" if which == "image" else "mobile_"
        original = getattr(self, f"{prefix}original")
        if not original:
            return []
        derivatives = getattr(self, f"{prefix}derivatives")
        # A GIF is its own derivative; list each file once.
        return list(dict.fromkeys([original, *(d["name"] for d in derivatives)]))

    def image_derivative_urls(self, which: str = "image") -> list[dict]:
        from store_backend.services.media import media_url  # noqa: PLC0415

        prefix = "image_" if which == "image" else "mobile_"
        return [
            {"width": d["width"], "url": media_url(d["name"])}
            for d in getattr(self, f"{prefix}derivatives")
        ]


class HomepageLayout(ApprovalFields):
    """The Storefront home page: one document for the whole shop, always row 1 (see
    `store_backend.services.homepage`; ADR 0012). `sections` is the ordered list of
    Homepage sections as JSON; their shape is checked in code, never trusted here."""

    # The layout is always live: a Staff edit is a pending change, never a draft row.
    status = models.CharField(
        max_length=16,
        choices=ApprovalStatus,
        default=ApprovalStatus.PUBLISHED,
    )
    sections = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(pk=1),
                name="catalog_homepage_layout_singleton",
            ),
        ]

    def __str__(self) -> str:
        return "Homepage layout"


def default_overwrite() -> list[str]:
    """What a re-import may overwrite unless the Owner says otherwise."""
    return ["cost_price", "stock"]


class ImportSource(models.Model):
    """A named origin of XML product files and how its fields map to store fields.

    Nested files have a product element with a variant element inside; flat files have
    one row per Variant, grouped into Products by `group_field`. Mapping paths are
    relative to the product element (product fields) or the variant element, or the row
    (variant fields): `title`, `images/image`, `@id`, `price/@currency`.
    """

    class Shape(models.TextChoices):
        NESTED = "nested", "Nested"
        FLAT = "flat", "Flat"

    name = models.CharField(max_length=100, unique=True)
    shape = models.CharField(max_length=8, choices=Shape)
    item_path = models.CharField(max_length=500)
    variant_path = models.CharField(max_length=500, blank=True)
    group_field = models.CharField(max_length=200, blank=True)
    mapping = models.JSONField(default=dict)
    # How the file's own values map to the store's, saved with the source:
    # Category: file value -> store Category id and Product class id (or none, for
    # the source default). Option values: Option id -> file value -> OptionValue id.
    # `colour_matches` and `size_matches` are the old form, carried into
    # `option_matches` by migration 0049 and read by nothing now (store-infra#354).
    category_matches = models.JSONField(default=dict, blank=True)
    option_matches = models.JSONField(default=dict, blank=True, db_default={})
    colour_matches = models.JSONField(default=dict, blank=True)
    size_matches = models.JSONField(default=dict, blank=True)

    class StockMode(models.TextChoices):
        THEIRS = "theirs", "Their stock (shown only)"
        MINE = "mine", "My stock (replaces the shop's)"

    stock_mode = models.CharField(
        max_length=8,
        choices=StockMode,
        default=StockMode.THEIRS,
    )
    # The price rule: the file's price, or the file's price x markup, rounded to
    # `price_round` lira (1, 5 or 10).
    price_markup = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
    )
    price_round = models.PositiveSmallIntegerField(default=1)
    # Where the file can be fetched from. The link carries its own token, so it is
    # private to the Owner and never logged or put in a message.
    url = models.CharField(max_length=2000, blank=True)

    # Fetch the address on its own every this many minutes (one of
    # `services.import_sources.PERIODS`); empty is off, and a source with no address
    # is never fetched.
    fetch_every_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    # When the last scheduled fetch started (set by the sweep, never from outside).
    last_scheduled_at = models.DateTimeField(null=True, blank=True)
    # Fields a re-import may overwrite: see `services.import_sources.OVERWRITABLE`.
    overwrite = models.JSONField(default=default_overwrite, blank=True)
    default_product_class = models.ForeignKey(
        "catalogue.ProductClass",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class ImportedItem(models.Model):
    """A Product this source brought in (or linked), under the source's own code."""

    source = models.ForeignKey(
        ImportSource,
        on_delete=models.CASCADE,
        related_name="imported_items",
    )
    code = models.CharField(max_length=200)
    product = models.ForeignKey(
        "catalogue.Product",
        on_delete=models.CASCADE,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source", "code"],
                name="catalog_imported_item_code_unique",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.source_id}:{self.code}"


class ImportedVariant(models.Model):
    """A Variant this source brought in (or linked by barcode), under its own code."""

    source = models.ForeignKey(
        ImportSource,
        on_delete=models.CASCADE,
        related_name="imported_variants",
    )
    code = models.CharField(max_length=200)
    variant = models.ForeignKey(
        "catalogue.Product",
        on_delete=models.CASCADE,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source", "code"],
                name="catalog_imported_variant_code_unique",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.source_id}:{self.code}"


class ImportRun(models.Model):
    """One apply of ticked items from a file: queued, run in chunks, then reported."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        STOPPED = "stopped", "Stopped by the safety brake"

    source = models.ForeignKey(
        ImportSource,
        on_delete=models.CASCADE,
        related_name="runs",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    status = models.CharField(max_length=8, choices=Status, default=Status.QUEUED)

    class Trigger(models.TextChoices):
        MANUAL = "manual", "Manual"
        SCHEDULED = "scheduled", "Scheduled"

    # Who started it: a person (an upload or "fetch now") or the schedule.
    trigger = models.CharField(max_length=9, choices=Trigger, default=Trigger.MANUAL)
    # New items a scheduled run left for review: it applies updates only.
    waiting = models.PositiveIntegerField(default=0)
    # The ticked items, planned: dropped when the run finishes.
    payload = models.JSONField(default=list)
    done = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)
    # One entry per item: {"code", "title", "outcome": created|skipped, "reason"}.
    results = models.JSONField(default=list)
    # Photos to download once their Products exist: {"code", "product_id", "url",
    # "colour_id" | None}, worked through from `photo_offset`; dropped with the payload.
    photo_jobs = models.JSONField(default=list)
    photo_offset = models.PositiveIntegerField(default=0)
    # Why the safety brake applied nothing, or why a scheduled fetch failed (empty when
    # neither happened), and the known items
    # the file did not have: {"code", "title"}.
    stopped_reasons = models.JSONField(default=list)
    missing = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Run {self.pk} ({self.status})"

    @property
    def photos_total(self) -> int:
        """Photos to fetch for this run (equal to those done once it has finished)."""
        if self.status == self.Status.DONE:
            return self.photo_offset
        return len(self.photo_jobs)

    @property
    def photos_done(self) -> int:
        return self.photo_offset
