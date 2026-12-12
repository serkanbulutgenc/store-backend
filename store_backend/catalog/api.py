# ruff: noqa: TC001, TC002, TC003
"""Dashboard catalog endpoints: Products and Variants, Categories, Brands, the Colour
list, stock adjustments and the low-stock list.

Cost price is Owner-only: for anyone else it is left out of responses (not nulled) and
rejected on input.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from typing import Literal

from django.db.models import Count
from django.db.models import F
from django.db.models import Q
from django.shortcuts import get_object_or_404
from ninja import Field
from ninja import File
from ninja import Form
from ninja import Router
from ninja import Schema
from ninja.files import UploadedFile
from ninja.pagination import paginate
from oscar.apps.catalogue.models import Category
from oscar.apps.catalogue.models import Product
from oscar.apps.catalogue.models import ProductClass
from pydantic import field_validator

from store_backend.api.errors import UnprocessableError
from store_backend.api.money import Money
from store_backend.api.ordering import apply_ordering
from store_backend.api.pagination import PageOffsetPagination
from store_backend.api.permissions import requires
from store_backend.api.variant_options import VariantOptionOut
from store_backend.api.variant_options import VariantValueOut
from store_backend.catalog.models import AgeGroup
from store_backend.catalog.models import Brand
from store_backend.catalog.models import Colour
from store_backend.catalog.models import Gender
from store_backend.catalog.models import OptionValue
from store_backend.catalog.models import ProductPhoto
from store_backend.catalog.models import ProductStatus
from store_backend.services import attributes
from store_backend.services import brand_logo
from store_backend.services import bulk
from store_backend.services import catalog
from store_backend.services import catalog_policy
from store_backend.services import catalog_views as views
from store_backend.services import categories
from store_backend.services import google_feed
from store_backend.services import google_taxonomy
from store_backend.services import media
from store_backend.services import option_admin
from store_backend.services import product_classes
from store_backend.services import size_guides
from store_backend.services import stock
from store_backend.staff.permissions import Perm

router = Router(tags=["catalog"])

PRODUCT_ORDERING = {"id", "title", "shelf_price", "status"}


def _bulk_results(ids: list[int], action) -> list[dict]:
    return [
        {"id": pk, "outcome": outcome, "code": code, "message": message}
        for pk, outcome, code, message in bulk.apply(ids, action)
    ]


# --- schemas ---------------------------------------------------------------


class NamedOut(Schema):
    id: int
    name: str


class BrandOut(NamedOut):
    own_brand: bool
    menu_item_count: int  # Menu items that block deleting it (ADR 0007)
    logo_status: str  # "" (no logo), "processing", "ready" or "failed"
    logo_url: str | None  # set once the logo is ready
    logo_error: str


class ColourOut(Schema):
    id: int
    name: str
    code: str
    hex_code: str
    is_active: bool


class ColourIn(Schema):
    name: str
    hex_code: str


class ColourPatch(Schema):
    name: str | None = None
    hex_code: str | None = None
    is_active: bool | None = None


class BulkColourActiveIn(Schema):
    ids: list[int] = Field(min_length=1, max_length=bulk.MAX_ITEMS)
    is_active: bool

    @field_validator("ids")
    @classmethod
    def distinct(cls, ids):
        if len(set(ids)) != len(ids):
            msg = "Aynı renk bir işlemde iki kez gönderilemez."
            raise ValueError(msg)
        return ids


class BulkColourResult(Schema):
    id: int
    outcome: bulk.Outcome
    code: str | None = None
    message: str | None = None


class BulkReferenceDeleteIn(Schema):
    ids: list[int] = Field(min_length=1, max_length=bulk.MAX_ITEMS)

    @field_validator("ids")
    @classmethod
    def distinct(cls, ids):
        if len(set(ids)) != len(ids):
            msg = "Aynı kayıt bir işlemde iki kez gönderilemez."
            raise ValueError(msg)
        return ids


class BulkReferenceDeleteResult(Schema):
    id: int
    outcome: bulk.Outcome
    code: str | None = None
    message: str | None = None


class BrandIn(Schema):
    name: str
    own_brand: bool = False


class BrandPatch(Schema):
    name: str | None = None
    own_brand: bool | None = None


class ImageDerivativeOut(Schema):
    width: int
    url: str


class CategoryImageOut(Schema):
    status: str
    alt_text: str
    original_url: str
    width: int
    height: int
    derivatives: list[ImageDerivativeOut]
    error: str


class GoogleCategoryOut(Schema):
    id: int
    path: str
    inherited: bool = Field(
        description="True when it comes from an ancestor, not the Category itself.",
    )


class GoogleCategoryChoiceOut(Schema):
    id: int
    path: str


class CategoryOut(Schema):
    id: int
    name: str
    slug: str
    parent_id: int | None
    depth: int
    child_count: int
    product_count: int
    menu_item_count: int  # Menu items that block deleting it (ADR 0007)
    sort_order: int
    is_hidden: bool
    show_on_home: bool
    home_order: int
    description: str
    seo_title: str
    seo_description: str
    google_category: GoogleCategoryOut | None
    image: CategoryImageOut | None


class CategoryMoveIn(Schema):
    parent_id: int | None = None  # null: the top level


class CategoryPatch(Schema):
    name: str | None = None
    description: str | None = None
    seo_title: str | None = None
    seo_description: str | None = None
    is_hidden: bool | None = None
    show_on_home: bool | None = None
    home_order: int | None = None
    image_alt: str | None = None
    google_category_id: int | None = None  # null removes the Category's own choice


class CategoryReorderIn(Schema):
    parent_id: int | None = None
    ids: list[int] = Field(..., max_length=500)


class CategoryIn(Schema):
    name: str
    parent_id: int | None = None


class ClassOptionValueOut(Schema):
    id: int
    name: str
    hex_code: str | None = Field(description="The swatch; colour Options only.")
    is_active: bool = Field(description="A deactivated value cannot be chosen.")


class ClassOptionOut(Schema):
    id: int
    name: str
    meaning: str = Field(description="colour, size, material, pattern or empty.")
    changes_photos: bool = Field(description="Photos are tagged with its values.")
    values: list[ClassOptionValueOut]


class ProductClassOut(Schema):
    id: int
    name: str
    options: list[ClassOptionOut] = Field(
        description="The class's Options in order; Variants have one value of each.",
    )
    size_scheme: str
    sizes: list[str]
    default_kdv_rate: Money
    is_hygiene: bool
    default_desi: int
    default_gender: Gender | None
    default_age_group: AgeGroup | None
    product_count: int | None = None


class SizeGuideIO(Schema):
    text: str


class ClassOptionPickIn(Schema):
    option_id: int
    changes_photos: bool = False


class ClassOptionsIn(Schema):
    options: list[ClassOptionPickIn] = Field(
        description="Zero to three Options, in order; at most one changes the Photos.",
    )


class ProductClassIn(Schema):
    name: str
    size_scheme: str | None = Field(
        default=None,
        description="Kept for imports until the old columns go; empty is letters.",
    )
    options: list[ClassOptionPickIn] | None = Field(
        default=None,
        description="The class's Options; left out, the old mirror picks them.",
    )
    default_kdv_rate: Decimal
    is_hygiene: bool = False
    default_desi: int = 1
    default_gender: Gender | None = None
    default_age_group: AgeGroup | None = None


class ProductClassPatch(Schema):
    name: str | None = None
    size_scheme: str | None = None
    default_kdv_rate: Decimal | None = None
    is_hygiene: bool | None = None
    default_desi: int | None = None
    default_gender: Gender | None = None  # null removes the default
    default_age_group: AgeGroup | None = None  # null removes the default


class AttributeOptionOut(Schema):
    id: int
    label: str


class AttributeOut(Schema):
    id: int
    product_class_id: int
    name: str
    kind: str
    is_multiple: bool
    is_filterable: bool
    sort_order: int
    options: list[AttributeOptionOut]
    product_count: int


class AttributeIn(Schema):
    name: str
    kind: str
    is_multiple: bool = False
    is_filterable: bool = False
    options: list[str] = Field(default_factory=list)


class AttributePatch(Schema):
    name: str | None = None
    is_filterable: bool | None = None
    sort_order: int | None = None


class AttributeOptionIn(Schema):
    label: str


class AttributeOptionPatch(Schema):
    label: str | None = None
    sort_order: int | None = None


class AttributeValueIO(Schema):
    attribute_id: int
    text: str | None = None
    option_ids: list[int] = Field(default_factory=list)


class AttributeValuesIn(Schema):
    values: list[AttributeValueIO]


class ProductIn(Schema):
    title: str
    product_class_id: int
    category_id: int
    shelf_price: Money
    old_price: Money | None = None
    brand_id: int | None = None
    kdv_rate: Decimal | None = None
    low_stock_threshold: int | None = None
    desi: int | None = None
    gender: Gender | None = None  # None follows the Product class
    age_group: AgeGroup | None = None
    slug: str | None = None
    description: str = ""
    # Owner only:
    cost_price: Money | None = None


class ProductPatch(Schema):
    title: str | None = None
    category_id: int | None = None
    brand_id: int | None = None
    shelf_price: Money | None = None
    old_price: Money | None = None
    kdv_rate: Decimal | None = None
    low_stock_threshold: int | None = None
    desi: int | None = None
    gender: Gender | None = None  # null goes back to the Product class default
    age_group: AgeGroup | None = None
    keep_out_of_google: bool | None = None
    slug: str | None = None
    description: str | None = None
    size_guide: str | None = None  # the Product's override; null or empty removes it
    fit_note: str | None = None  # one line of plain text; null or empty removes it
    # Owner only:
    cost_price: Money | None = None


class StatusIn(Schema):
    status: ProductStatus


class BulkStatusIn(Schema):
    ids: list[int] = Field(min_length=1, max_length=bulk.MAX_ITEMS)
    status: Literal["published", "draft"]

    @field_validator("ids")
    @classmethod
    def distinct(cls, ids):
        if len(set(ids)) != len(ids):
            msg = "Aynı ürün bir işlemde iki kez gönderilemez."
            raise ValueError(msg)
        return ids


class BulkProductResult(Schema):
    id: int
    outcome: bulk.Outcome
    code: str | None = None
    message: str | None = None


class VariantIn(Schema):
    value_ids: list[int] = Field(
        ...,
        max_length=3,
        description="One value of each Option of the Product's class.",
    )
    sku: str | None = None
    barcode: str | None = None
    stock: int = Field(0, ge=0)
    price_override: Money | None = None


class VariantPatch(Schema):
    sku: str | None = None
    barcode: str | None = None
    price_override: Money | None = None


class StockAdjustmentIn(Schema):
    delta: int = Field(..., ge=-100000, le=100000)
    reason: str = Field(..., max_length=200)


class OptionChoicesIn(Schema):
    option_id: int
    value_ids: list[int] = Field(..., max_length=50)


class VariantGenerateIn(Schema):
    choices: list[OptionChoicesIn] = Field(
        ...,
        max_length=3,
        description="The values to combine, for every Option of the class.",
    )
    stock: int = Field(0, ge=0, le=100000)
    price_override: Money | None = None


class SkippedCombinationOut(Schema):
    options: list[VariantValueOut]


class VariantGenerateOut(Schema):
    created: list[VariantOut]
    skipped: list[SkippedCombinationOut]


class StockGridCellIn(Schema):
    variant_id: int
    delta: int = Field(..., ge=-100000, le=100000)


class StockGridIn(Schema):
    reason: str = Field(..., max_length=200)
    cells: list[StockGridCellIn] = Field(..., max_length=500)


class StockOut(Schema):
    on_hand: int
    allocated: int
    waiting: int = Field(
        description="Shoppers waiting for a Stock alert on this Variant (confirmed, "
        "not lapsed). Never their addresses.",
    )


class VariantOut(Schema):
    id: int
    product_id: int
    sku: str
    barcode: str | None
    barcode_is_valid_gtin: bool | None = Field(
        description="Null without a barcode. A barcode that is not a valid GTIN is "
        "kept, but the Product feed will not send it.",
    )
    colour: ColourOut | None = Field(description="Only a class with a colour Option.")
    size: str
    options: list[VariantValueOut] = Field(
        description="The Variant's value of each Option of its class, in order.",
    )
    price_override: Money | None
    stock: StockOut
    is_low_stock: bool


class WinningCampaignOut(Schema):
    id: int
    name: str
    percentage: Money


class ProductListOut(Schema):
    id: int
    title: str
    slug: str
    status: ProductStatus
    category: NamedOut | None
    shelf_price: Money
    variant_count: int
    stock_total: int
    menu_item_count: int  # Menu items that block deleting it (ADR 0007)
    campaign: WinningCampaignOut | None  # the Campaign pricing it right now


class ProductOut(Schema):
    id: int
    title: str
    slug: str
    status: ProductStatus
    product_class: ProductClassOut
    category: NamedOut | None
    brand: NamedOut | None
    shelf_price: Money
    old_price: Money | None
    kdv_rate: Money
    low_stock_threshold: int
    desi: int | None
    gender: Gender | None  # in effect: the override or the class default
    gender_inherited: bool  # True when the Product has no override
    age_group: AgeGroup | None
    age_group_inherited: bool
    keep_out_of_google: bool
    description: str
    size_guide: str | None  # the Product's own override, not the class's
    fit_note: str
    variants: list[VariantOut]
    attribute_values: list[AttributeValueIO]
    # Owner only; left out of the response for everyone else.
    cost_price: Money | None = None
    menu_item_count: int = 0  # Menu items that block deleting it (ADR 0007)
    campaign: WinningCampaignOut | None = None  # the Campaign pricing it right now


class LowStockOut(Schema):
    variant_id: int
    product_id: int
    product_title: str
    sku: str
    colour: str
    size: str
    options: list[VariantOptionOut]
    on_hand: int
    threshold: int


# --- reference data --------------------------------------------------------


@router.get(
    "/product-classes",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_list_product_classes",
    response=list[ProductClassOut],
)
def list_product_classes(request):
    classes = ProductClass.objects.select_related("profile").order_by("pk")
    counts = dict(
        Product.objects.values_list("product_class_id")
        .annotate(n=Count("pk"))
        .values_list("product_class_id", "n"),
    )
    return [views.product_class_dict(pc, counts.get(pc.pk, 0)) for pc in classes]


@router.post(
    "/product-classes",
    auth=requires(Perm.MANAGE_PRODUCT_CLASSES),
    operation_id="catalog_create_product_class",
    response={201: ProductClassOut},
)
def create_product_class(request, data: ProductClassIn):
    fields = {k: v for k, v in data.dict().items() if k != "size_scheme" or v}
    if data.options is not None:
        fields["options"] = [o.dict() for o in data.options]
    pc = product_classes.create(request.auth, **fields)
    return 201, views.product_class_dict(pc, 0)


@router.patch(
    "/product-classes/{class_id}",
    auth=requires(Perm.MANAGE_PRODUCT_CLASSES),
    operation_id="catalog_update_product_class",
    response=ProductClassOut,
)
def update_product_class(request, class_id: int, data: ProductClassPatch):
    # For the other fields a null means "unchanged"; for these it clears.
    clearable = {"default_gender", "default_age_group"}
    changes = {
        k: v
        for k, v in data.dict(exclude_unset=True).items()
        if v is not None or k in clearable
    }
    pc = product_classes.update(request.auth, class_id, changes)
    return views.product_class_dict(pc, product_classes.product_count(pc.pk))


@router.put(
    "/product-classes/{class_id}/options",
    auth=requires(Perm.MANAGE_OPTIONS),
    operation_id="catalog_set_class_options",
    response=ProductClassOut,
)
def set_class_options(request, class_id: int, data: ClassOptionsIn):
    """Owner only. Refused once the class has Products."""
    pc = option_admin.set_class_options(
        request.auth,
        class_id,
        [o.dict() for o in data.options],
    )
    return views.product_class_dict(pc, product_classes.product_count(pc.pk))


@router.post(
    "/product-classes/bulk/delete",
    auth=requires(Perm.MANAGE_PRODUCT_CLASSES),
    operation_id="catalog_bulk_delete_product_classes",
    response=list[BulkReferenceDeleteResult],
)
def bulk_delete_product_classes(request, data: BulkReferenceDeleteIn):
    """One result per Product class; one with Products is refused with the reason."""

    def delete(pk: int):
        product_classes.delete(request.auth, pk)

    return _bulk_results(data.ids, delete)


@router.get(
    "/product-classes/{class_id}/size-guide",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_get_class_size_guide",
    response=SizeGuideIO,
)
def get_class_size_guide(request, class_id: int):
    return {"text": size_guides.get_class_guide(class_id)}


@router.put(
    "/product-classes/{class_id}/size-guide",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_set_class_size_guide",
    response=SizeGuideIO,
)
def set_class_size_guide(request, class_id: int, data: SizeGuideIO):
    return {"text": size_guides.set_class_guide(request.auth, class_id, data.text)}


@router.delete(
    "/product-classes/{class_id}",
    auth=requires(Perm.MANAGE_PRODUCT_CLASSES),
    operation_id="catalog_delete_product_class",
    response={204: None},
)
def delete_product_class(request, class_id: int):
    product_classes.delete(request.auth, class_id)
    return 204, None


@router.get(
    "/product-classes/{class_id}/attributes",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_list_attributes",
    response=list[AttributeOut],
)
def list_attributes(request, class_id: int):
    return attributes.list_for_class(class_id)


@router.post(
    "/product-classes/{class_id}/attributes",
    auth=requires(Perm.MANAGE_ATTRIBUTES),
    operation_id="catalog_create_attribute",
    response={201: AttributeOut},
)
def create_attribute(request, class_id: int, data: AttributeIn):
    return 201, attributes.create(request.auth, class_id, **data.dict())


@router.patch(
    "/attributes/{attribute_id}",
    auth=requires(Perm.MANAGE_ATTRIBUTES),
    operation_id="catalog_update_attribute",
    response=AttributeOut,
)
def update_attribute(request, attribute_id: int, data: AttributePatch):
    return attributes.update(
        request.auth,
        attribute_id,
        data.dict(exclude_unset=True),
    )


@router.delete(
    "/attributes/{attribute_id}",
    auth=requires(Perm.MANAGE_ATTRIBUTES),
    operation_id="catalog_delete_attribute",
    response={204: None},
)
def delete_attribute(request, attribute_id: int, confirm: bool = False):  # noqa: FBT001, FBT002
    attributes.delete(request.auth, attribute_id, confirm=confirm)
    return 204, None


@router.post(
    "/attributes/{attribute_id}/options",
    auth=requires(Perm.MANAGE_ATTRIBUTES),
    operation_id="catalog_add_attribute_option",
    response={201: AttributeOptionOut},
)
def add_attribute_option(request, attribute_id: int, data: AttributeOptionIn):
    return 201, attributes.add_option(request.auth, attribute_id, data.label)


@router.patch(
    "/attribute-options/{option_id}",
    auth=requires(Perm.MANAGE_ATTRIBUTES),
    operation_id="catalog_update_attribute_option",
    response=AttributeOptionOut,
)
def update_attribute_option(request, option_id: int, data: AttributeOptionPatch):
    return attributes.update_option(
        request.auth,
        option_id,
        data.dict(exclude_unset=True),
    )


@router.delete(
    "/attribute-options/{option_id}",
    auth=requires(Perm.MANAGE_ATTRIBUTES),
    operation_id="catalog_delete_attribute_option",
    response={204: None},
)
def delete_attribute_option(request, option_id: int, confirm: bool = False):  # noqa: FBT001, FBT002
    attributes.delete_option(request.auth, option_id, confirm=confirm)
    return 204, None


@router.put(
    "/products/{product_id}/attributes",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_set_product_attributes",
    response=list[AttributeValueIO],
)
def set_product_attributes(request, product_id: int, data: AttributeValuesIn):
    """Replace the values of the attributes named in the body; others stay."""
    product = catalog.get_product(product_id)
    return attributes.set_values(
        product,
        [
            attributes.ValueInput(v.attribute_id, v.text, tuple(v.option_ids))
            for v in data.values
        ],
    )


@router.get(
    "/colours",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_list_colours",
    response=list[ColourOut],
)
def list_colours(request):
    return Colour.objects.all()


@router.post(
    "/colours",
    auth=requires(Perm.MANAGE_COLOURS),
    operation_id="catalog_create_colour",
    response={201: ColourOut},
)
def create_colour(request, data: ColourIn):
    return 201, catalog.create_colour(data.name, data.hex_code)


@router.post(
    "/colours/bulk/active",
    auth=requires(Perm.MANAGE_COLOURS),
    operation_id="catalog_bulk_set_colour_active",
    response=list[BulkColourResult],
)
def bulk_set_colour_active(request, data: BulkColourActiveIn):
    """Activate or deactivate. One result per Colour; one already there is skipped."""

    def change(pk: int):
        if not catalog.set_colour_active(request.auth, pk, active=data.is_active):
            return bulk.SKIPPED
        return None

    return _bulk_results(data.ids, change)


@router.post(
    "/colours/bulk/delete",
    auth=requires(Perm.DELETE_CATALOGUE),
    operation_id="catalog_bulk_delete_colours",
    response=list[BulkReferenceDeleteResult],
)
def bulk_delete_colours(request, data: BulkReferenceDeleteIn):
    """Owner only. One result per Colour; one in use is refused with the reason."""

    def delete(pk: int):
        catalog.delete_colour(request.auth, catalog.existing(Colour, pk))

    return _bulk_results(data.ids, delete)


@router.patch(
    "/colours/{colour_id}",
    auth=requires(Perm.MANAGE_COLOURS),
    operation_id="catalog_update_colour",
    response=ColourOut,
)
def update_colour(request, colour_id: int, data: ColourPatch):
    colour = get_object_or_404(Colour, pk=colour_id)
    changes = data.model_dump(exclude_unset=True)
    return catalog.update_colour(colour, actor=request.auth, **changes)


@router.delete(
    "/colours/{colour_id}",
    auth=requires(Perm.DELETE_CATALOGUE),
    operation_id="catalog_delete_colour",
    response={204: None},
)
def delete_colour(request, colour_id: int):
    """Owner only. Refused while a Variant or photo uses the Colour."""
    catalog.delete_colour(request.auth, get_object_or_404(Colour, pk=colour_id))
    return 204, None


@router.get(
    "/brands",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_list_brands",
    response=list[BrandOut],
)
def list_brands(request):
    counts = catalog.brand_menu_item_counts()
    return [views.brand_dict(b, counts) for b in Brand.objects.all()]


@router.post(
    "/brands",
    auth=requires(Perm.MANAGE_BRANDS),
    operation_id="catalog_create_brand",
    response={201: BrandOut},
)
def create_brand(request, data: BrandIn):
    brand = catalog.create_brand(data.name, own_brand=data.own_brand)
    return 201, views.brand_dict(brand, {})


@router.patch(
    "/brands/{brand_id}",
    auth=requires(Perm.MANAGE_BRANDS),
    operation_id="catalog_update_brand",
    response=BrandOut,
)
def update_brand(request, brand_id: int, data: BrandPatch):
    brand = catalog.update_brand(
        get_object_or_404(Brand, pk=brand_id),
        name=data.name,
        own_brand=data.own_brand,
    )
    return views.brand_dict(brand, catalog.brand_menu_item_counts())


@router.post(
    "/brands/{brand_id}/logo",
    auth=requires(Perm.MANAGE_BRANDS),
    operation_id="catalog_upload_brand_logo",
    response=BrandOut,
)
def upload_brand_logo(request, brand_id: int, file: File[UploadedFile]):
    """One logo (PNG, JPEG or WebP, up to 2 MB, long edge at least 200 px), replacing
    any existing one; derivatives are made in the background."""
    brand = brand_logo.upload(get_object_or_404(Brand, pk=brand_id), file)
    return views.brand_dict(brand, catalog.brand_menu_item_counts())


@router.delete(
    "/brands/{brand_id}/logo",
    auth=requires(Perm.MANAGE_BRANDS),
    operation_id="catalog_delete_brand_logo",
    response=BrandOut,
)
def delete_brand_logo(request, brand_id: int):
    brand = brand_logo.remove(get_object_or_404(Brand, pk=brand_id))
    return views.brand_dict(brand, catalog.brand_menu_item_counts())


@router.post(
    "/brands/bulk/delete",
    auth=requires(Perm.DELETE_CATALOGUE),
    operation_id="catalog_bulk_delete_brands",
    response=list[BulkReferenceDeleteResult],
)
def bulk_delete_brands(request, data: BulkReferenceDeleteIn):
    """Owner only. One result per Brand; one in use is refused with the reason."""

    def delete(pk: int):
        catalog.delete_brand(request.auth, catalog.existing(Brand, pk))

    return _bulk_results(data.ids, delete)


@router.delete(
    "/brands/{brand_id}",
    auth=requires(Perm.DELETE_CATALOGUE),
    operation_id="catalog_delete_brand",
    response={204: None},
)
def delete_brand(request, brand_id: int):
    """Owner only. Refused while Products or Menu items use the Brand."""
    catalog.delete_brand(request.auth, get_object_or_404(Brand, pk=brand_id))
    return 204, None


@router.get(
    "/categories",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_list_categories",
    response=list[CategoryOut],
)
def list_categories(request):
    counts = categories.product_counts()
    menu_counts = categories.menu_item_counts()
    google = categories.google_category_choices()
    return [
        views.category_dict(c, counts, menu_counts, google)
        for c in Category.objects.all().order_by("path")
    ]


@router.get(
    "/google-categories",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_search_google_categories",
    response=list[GoogleCategoryChoiceOut],
)
def search_google_categories(request, q: str = ""):
    """Google's product categories matching the typed words, at most 20."""
    return [{"id": e.id, "path": e.path} for e in google_taxonomy.search(q)]


@router.post(
    "/categories",
    auth=requires(Perm.MANAGE_CATEGORIES),
    operation_id="catalog_create_category",
    response={201: CategoryOut},
)
def create_category(request, data: CategoryIn):
    parent = catalog.ref(Category, data.parent_id, "parent_id")
    return 201, views.category_dict(catalog.create_category(data.name, parent=parent))


# Declared before the `{category_id}` routes: that pattern would match "reorder".
@router.post(
    "/categories/reorder",
    auth=requires(Perm.MANAGE_CATEGORIES),
    operation_id="catalog_reorder_categories",
    response=list[CategoryOut],
)
def reorder_categories(request, data: CategoryReorderIn):
    """Save the order of one sibling group (the top level when parent_id is null)."""
    parent = catalog.ref(Category, data.parent_id, "parent_id")
    ordered = categories.reorder(parent, data.ids)
    return [views.category_dict(c) for c in ordered]


@router.patch(
    "/categories/{category_id}",
    auth=requires(Perm.MANAGE_CATEGORIES),
    operation_id="catalog_update_category",
    response=CategoryOut,
)
def update_category(request, category_id: int, data: CategoryPatch):
    """Rename and/or edit properties; only the fields sent are changed."""
    c = get_object_or_404(Category, pk=category_id)
    changes = data.model_dump(exclude_unset=True)
    if "name" in changes:
        if changes["name"] is None:
            msg = "Ad girin."
            raise UnprocessableError(msg, fields={"name": [msg]})
        c = catalog.update_category(c, name=changes.pop("name"))
    if changes:
        for field in ("is_hidden", "show_on_home", "home_order"):
            if field in changes and changes[field] is None:
                msg = "Geçersiz değer."
                raise UnprocessableError(msg, fields={field: [msg]})
        categories.update(c, changes)
    return views.category_dict(Category.objects.get(pk=c.pk))


@router.post(
    "/categories/{category_id}/move",
    auth=requires(Perm.RESTRUCTURE_CATEGORIES),
    operation_id="catalog_move_category",
    response=CategoryOut,
)
def move_category(request, category_id: int, data: CategoryMoveIn):
    """Owner only. Moves the Category with its subtree; it goes last among its new
    siblings."""
    category = get_object_or_404(Category, pk=category_id)
    parent = catalog.ref(Category, data.parent_id, "parent_id")
    return views.category_dict(categories.move(request.auth, category, parent))


@router.delete(
    "/categories/{category_id}",
    auth=requires(Perm.RESTRUCTURE_CATEGORIES),
    operation_id="catalog_delete_category",
    response={204: None},
)
def delete_category(request, category_id: int):
    """Owner only. Refused while the Category has children, Products or Menu items."""
    categories.delete(request.auth, get_object_or_404(Category, pk=category_id))
    return 204, None


@router.post(
    "/categories/{category_id}/image",
    auth=requires(Perm.MANAGE_CATEGORIES),
    operation_id="catalog_upload_category_image",
    response=CategoryOut,
)
def upload_category_image(request, category_id: int, file: File[UploadedFile]):
    """One image (JPEG, PNG or WebP), replacing any existing one; derivatives are made
    in the background and the image reports `processing` until they exist."""
    c = get_object_or_404(Category, pk=category_id)
    categories.upload_image(c, file)
    return views.category_dict(Category.objects.get(pk=c.pk))


@router.delete(
    "/categories/{category_id}/image",
    auth=requires(Perm.MANAGE_CATEGORIES),
    operation_id="catalog_delete_category_image",
    response=CategoryOut,
)
def delete_category_image(request, category_id: int):
    c = get_object_or_404(Category, pk=category_id)
    categories.remove_image(c)
    return views.category_dict(Category.objects.get(pk=c.pk))


# --- products and variants -----------------------------------------------------


@router.get(
    "/products",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_list_products_admin",
    response=list[ProductListOut],
)
@paginate(PageOffsetPagination)
def list_products(
    request,
    q: str | None = None,
    status: str | None = None,
    category_id: int | None = None,
    ordering: str | None = None,
):
    """Search by title, slug, or an exact SKU or barcode of any Variant."""
    qs = catalog.with_menu_item_count(
        Product.objects.filter(structure=Product.PARENT)
        .select_related("profile")
        .prefetch_related("categories", "children__stockrecords")
        .annotate(shelf_price=F("profile__shelf_price"), status=F("profile__status")),
    )
    if q:
        term = q.strip()
        qs = qs.filter(
            Q(title__icontains=term)
            | Q(profile__slug__icontains=term)
            | Q(children__variant_profile__sku__iexact=term)
            | Q(children__variant_profile__barcode=term),
        ).distinct()
    if status:
        if status not in ProductStatus.values:
            msg = "Geçersiz durum."
            raise UnprocessableError(msg, fields={"status": [msg]})
        qs = qs.filter(profile__status=status)
    if category_id:
        qs = qs.filter(categories__pk=category_id)
    qs = apply_ordering(qs, ordering or "-id", allowed=PRODUCT_ORDERING)
    return MappedRows(qs, views.list_dict, views.list_context)


class MappedRows:
    """Queryset-like wrapper: pagination counts and slices the queryset, then each
    row of the slice is mapped to its response dict."""

    def __init__(self, qs, fn, context=None) -> None:
        self.qs = qs
        self.fn = fn
        # Looks up, once for the slice, what each row's `fn` also needs.
        self.context = context

    def all(self) -> MappedRows:
        return self

    def count(self) -> int:
        return self.qs.count()

    def __getitem__(self, item):
        rows = list(self.qs[item])
        if self.context is None:
            return [self.fn(row) for row in rows]
        extra = self.context(rows)
        return [self.fn(row, extra) for row in rows]


@router.get(
    "/products/{product_id}",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_get_product",
    response=ProductOut,
    exclude_unset=True,
)
def get_product(request, product_id: int):
    return views.product_dict(request.auth, catalog.get_product(product_id))


@router.delete(
    "/products/{product_id}",
    auth=requires(Perm.DELETE_CATALOGUE),
    operation_id="catalog_delete_product",
    response={204: None},
)
def delete_product(request, product_id: int):
    """Owner only. Refused while the Product has Orders or Menu items; archive it
    instead."""
    catalog.remove_product(request.auth, catalog.get_product(product_id))
    return 204, None


@router.post(
    "/products",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_create_product",
    response={201: ProductOut},
    exclude_unset=True,
)
def create_product(request, data: ProductIn):
    user = request.auth
    catalog_policy.require_owner_fields_allowed(
        user,
        data.model_dump(exclude_unset=True),
    )
    ref = catalog.ref
    product = catalog.create_product(
        title=data.title,
        product_class=ref(ProductClass, data.product_class_id, "product_class_id"),
        category=ref(Category, data.category_id, "category_id"),
        shelf_price=data.shelf_price,
        old_price=data.old_price,
        brand=ref(Brand, data.brand_id, "brand_id"),
        cost_price=data.cost_price,
        kdv_rate=data.kdv_rate,
        low_stock_threshold=data.low_stock_threshold,
        desi=data.desi,
        gender=data.gender,
        age_group=data.age_group,
        slug=data.slug,
        description=data.description,
    )
    return 201, views.product_dict(user, catalog.get_product(product.pk))


@router.patch(
    "/products/{product_id}",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_update_product",
    response=ProductOut,
    exclude_unset=True,
)
def update_product(request, product_id: int, data: ProductPatch):
    user = request.auth
    product = catalog.patch_product(
        user,
        product_id,
        data.model_dump(exclude_unset=True),
    )
    return views.product_dict(user, product)


# Before `/products/{product_id}/...`, which would otherwise take "bulk" for an id.
@router.post(
    "/products/bulk/status",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_bulk_set_product_status",
    response=list[BulkProductResult],
)
def bulk_set_product_status(request, data: BulkStatusIn):
    """Publish or return to draft. One result per Product; archived ones are refused."""
    target = ProductStatus(data.status)

    def change(pk: int):
        if not catalog.change_status_in_bulk(request.auth, pk, target):
            return bulk.SKIPPED
        return None

    return [
        {"id": pk, "outcome": outcome, "code": code, "message": message}
        for pk, outcome, code, message in bulk.apply(data.ids, change)
    ]


@router.post(
    "/products/{product_id}/status",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_set_product_status",
    response=ProductOut,
    exclude_unset=True,
)
def set_product_status(request, product_id: int, data: StatusIn):
    """Publish or return to draft; archiving and unarchiving are Owner-only."""
    user = request.auth
    product = catalog.change_status(user, product_id, data.status)
    return views.product_dict(user, product)


@router.post(
    "/products/{product_id}/variants",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_create_variant",
    response={201: VariantOut},
)
def create_variant(request, product_id: int, data: VariantIn):
    product = catalog.get_product(product_id)
    variant = catalog.create_variant_from_values(
        product,
        value_ids=data.value_ids,
        sku=data.sku,
        barcode=data.barcode,
        stock=data.stock,
        price_override=data.price_override,
    )
    return 201, views.variant_dict(catalog.get_variant(variant.pk))


@router.post(
    "/products/{product_id}/variants/generate",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_generate_variants",
    response={201: VariantGenerateOut},
)
def generate_variants(request, product_id: int, data: VariantGenerateIn):
    """Create every missing combination of the chosen Option values; existing ones are
    reported as skipped."""
    product = catalog.get_product(product_id)
    created, skipped = catalog.generate_variants(
        product,
        choices={c.option_id: c.value_ids for c in data.choices},
        stock=data.stock,
        price_override=data.price_override,
    )
    return 201, {
        "created": [views.variant_dict(catalog.get_variant(v.pk)) for v in created],
        "skipped": [{"options": views.value_dicts(values)} for values in skipped],
    }


@router.patch(
    "/variants/{variant_id}",
    auth=requires(Perm.MANAGE_PRODUCTS),
    operation_id="catalog_update_variant",
    response=VariantOut,
)
def update_variant(request, variant_id: int, data: VariantPatch):
    catalog.update_variant(
        request.auth,
        catalog.get_variant(variant_id),
        **data.model_dump(exclude_unset=True),
    )
    return views.variant_dict(catalog.get_variant(variant_id))


@router.delete(
    "/variants/{variant_id}",
    auth=requires(Perm.DELETE_CATALOGUE),
    operation_id="catalog_delete_variant",
    response={204: None},
)
def delete_variant(request, variant_id: int):
    """Owner only. Refused with Orders and for a published Product's last Variant."""
    catalog.delete_variant(request.auth, catalog.get_variant(variant_id))
    return 204, None


# --- stock ---------------------------------------------------------------------


@router.post(
    "/variants/{variant_id}/stock-adjustments",
    auth=requires(Perm.ADJUST_STOCK),
    operation_id="catalog_adjust_stock",
    response=VariantOut,
)
def adjust_stock(request, variant_id: int, data: StockAdjustmentIn):
    variant = catalog.get_variant(variant_id)
    stock.adjust(request.auth, variant, delta=data.delta, reason=data.reason)
    return views.variant_dict(catalog.get_variant(variant_id))


@router.post(
    "/products/{product_id}/stock-grid",
    auth=requires(Perm.ADJUST_STOCK),
    operation_id="catalog_save_stock_grid",
    response=list[VariantOut],
)
def save_stock_grid(request, product_id: int, data: StockGridIn):
    """Apply the changed cells of the stock grid as audited adjustments, all or
    nothing. Returns every Variant of the Product with its new stock."""
    product = catalog.get_product(product_id)
    changes: dict[int, int] = {}
    for cell in data.cells:
        changes[cell.variant_id] = changes.get(cell.variant_id, 0) + cell.delta
    stock.adjust_many(request.auth, product, changes=changes, reason=data.reason)
    variants = product.children.select_related(
        "variant_profile__colour",
        "parent__profile",
    ).prefetch_related("stockrecords")
    return views.variant_dicts(variants.order_by("pk"))


@router.get(
    "/stock/low",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_list_low_stock",
    response=list[LowStockOut],
)
@paginate(PageOffsetPagination)
def list_low_stock(request):
    return MappedRows(stock.low_stock_variants(), views.low_stock_dict)


# --- product photos -------------------------------------------------------------


class ClassOptionValueRefOut(Schema):
    id: int
    name: str
    hex_code: str | None


class ProductImageOut(Schema):
    id: int
    product_id: int
    colour: ColourOut | None
    option_value: ClassOptionValueRefOut | None = Field(
        description="The value of the Photo-changing Option this Photo shows.",
    )
    sort_order: int
    is_primary: bool
    status: str
    alt_text: str  # what is shown: the custom text, else product name and colour
    custom_alt_text: str  # empty when the default applies
    original_url: str
    width: int
    height: int
    derivatives: list[ImageDerivativeOut]
    error: str


class ProductImagePatch(Schema):
    option_value_id: int | None = None  # null: shown with every value
    alt_text: str | None = None
    is_primary: bool | None = None


class ImageOrderIn(Schema):
    ids: list[int]


def _images(product: Product) -> list[ProductPhoto]:
    return list(
        ProductPhoto.objects.filter(product=product).select_related(
            "colour",
            "option_value__option",
            "product",
        ),
    )


def _image(pk: int) -> ProductPhoto:
    return get_object_or_404(
        ProductPhoto.objects.select_related(
            "colour",
            "option_value__option",
            "product__product_class",
        ),
        pk=pk,
    )


@router.get(
    "/products/{product_id}/images",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_list_product_images",
    response=list[ProductImageOut],
)
def list_product_images(request, product_id: int):
    return [views.image_dict(i) for i in _images(catalog.get_product(product_id))]


@router.post(
    "/products/{product_id}/images",
    auth=requires(Perm.MANAGE_PRODUCT_PHOTOS),
    operation_id="catalog_upload_product_image",
    response={201: ProductImageOut},
)
def upload_product_image(
    request,
    product_id: int,
    file: File[UploadedFile],
    option_value_id: Form[int | None] = None,
):
    """One photo per request (JPEG, PNG or WebP); processing continues in the
    background and the image reports `processing` until its derivatives exist.
    """
    product = catalog.get_product(product_id)
    value = catalog.ref(OptionValue, option_value_id, "option_value_id")
    image = media.upload(request.auth, product, file, option_value=value)
    return 201, views.image_dict(_image(image.pk))


class DescriptionImageOut(Schema):
    url: str


@router.post(
    "/description-images",
    auth=requires(
        Perm.MANAGE_PRODUCT_PHOTOS,
        or_any_of=(Perm.EDIT_STATIC_PAGES, Perm.EDIT_CAMPAIGN_PAGES),
    ),
    operation_id="catalog_upload_description_image",
    response={201: DescriptionImageOut},
)
def upload_description_image(request, file: File[UploadedFile]):
    """One image for a Product Description, Static page or Campaign page (JPEG, PNG
    or WebP). Returns its URL to put in the Markdown; nothing is attached to anything.
    """
    return 201, {"url": media.upload_description_image(file)}


@router.patch(
    "/images/{image_id}",
    auth=requires(Perm.MANAGE_PRODUCT_PHOTOS),
    operation_id="catalog_update_product_image",
    response=ProductImageOut,
)
def update_product_image(request, image_id: int, data: ProductImagePatch):
    image = _image(image_id)
    sent = data.model_dump(exclude_unset=True)
    changes: dict[str, Any] = {}
    if "option_value_id" in sent:
        changes["option_value"] = catalog.ref(
            OptionValue,
            sent["option_value_id"],
            "option_value_id",
        )
    if sent.get("alt_text") is not None:
        changes["alt_text"] = sent["alt_text"]
    if sent.get("is_primary") is not None:
        changes["is_primary"] = sent["is_primary"]
    media.update(request.auth, image, **changes)
    return views.image_dict(_image(image_id))


@router.delete(
    "/images/{image_id}",
    auth=requires(Perm.MANAGE_PRODUCT_PHOTOS),
    operation_id="catalog_delete_product_image",
    response={204: None},
)
def delete_product_image(request, image_id: int):
    media.delete(request.auth, _image(image_id))
    return 204, None


@router.post(
    "/products/{product_id}/images/order",
    auth=requires(Perm.MANAGE_PRODUCT_PHOTOS),
    operation_id="catalog_reorder_product_images",
    response=list[ProductImageOut],
)
def reorder_product_images(request, product_id: int, data: ImageOrderIn):
    product = catalog.get_product(product_id)
    media.reorder(request.auth, product, data.ids)
    return [views.image_dict(i) for i in _images(product)]


class FeedFlagOut(Schema):
    code: str
    skus: list[str]  # the Variants concerned, if any


class FeedRowOut(Schema):
    id: int
    title: str
    left_out: bool
    reasons: list[str]
    flags: list[FeedFlagOut]


class GoogleFeedOut(Schema):
    feed_url: str
    products: list[FeedRowOut]


@router.get(
    "/google-feed",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_google_feed",
    response=GoogleFeedOut,
)
def google_feed_listing(request):
    """The feed address, and the published Products left out of it or flagged."""
    return google_feed.listing()
