"""The Options management API: the Owner names Options and values and picks a Product
class's Options (store-infra#353)."""

from __future__ import annotations

from ninja import Field
from ninja import Router
from ninja import Schema

from store_backend.api.permissions import requires
from store_backend.services import option_admin
from store_backend.staff.permissions import Perm

router = Router(tags=["options"])


class OptionValueOut(Schema):
    id: int
    name: str
    code: str = Field(description="Joined into SKUs; fixed once a Variant uses it.")
    hex_code: str | None = Field(description="The swatch; colour Options only.")
    is_active: bool
    variant_count: int
    photo_count: int


class OptionOut(Schema):
    id: int
    name: str
    meaning: str = Field(description="colour, size, material, pattern or empty.")
    class_count: int = Field(description="Product classes that pick it.")
    values: list[OptionValueOut] = Field(description="In display order.")


class OptionIn(Schema):
    name: str
    meaning: str = ""


class OptionPatch(Schema):
    name: str | None = None
    meaning: str | None = None


class OptionValueIn(Schema):
    name: str
    code: str | None = Field(default=None, description="Made from the name if empty.")
    hex_code: str | None = None


class OptionValuePatch(Schema):
    name: str | None = None
    code: str | None = None
    hex_code: str | None = Field(default=None, description="Empty clears the swatch.")
    is_active: bool | None = None


class OptionValuesOrderIn(Schema):
    ids: list[int] = Field(description="Every value of the Option, in the new order.")


def _value_out(value_id: int, option_id: int) -> dict:
    option = option_admin.option_dict(option_id)
    return next(v for v in option["values"] if v["id"] == value_id)


@router.get(
    "/options",
    auth=requires(Perm.VIEW_PRODUCTS),
    operation_id="catalog_list_options",
    response=list[OptionOut],
)
def list_options(request):
    return option_admin.list_options()


@router.post(
    "/options",
    auth=requires(Perm.MANAGE_OPTIONS),
    operation_id="catalog_create_option",
    response={201: OptionOut},
)
def create_option(request, data: OptionIn):
    option = option_admin.create_option(
        request.auth,
        name=data.name,
        meaning=data.meaning,
    )
    return 201, option_admin.option_dict(option.pk)


@router.patch(
    "/options/{option_id}",
    auth=requires(Perm.MANAGE_OPTIONS),
    operation_id="catalog_update_option",
    response=OptionOut,
)
def update_option(request, option_id: int, data: OptionPatch):
    option = option_admin.update_option(
        request.auth,
        option_id,
        **data.model_dump(exclude_unset=True),
    )
    return option_admin.option_dict(option.pk)


@router.delete(
    "/options/{option_id}",
    auth=requires(Perm.MANAGE_OPTIONS),
    operation_id="catalog_delete_option",
    response={204: None},
)
def delete_option(request, option_id: int):
    """Refused while a Product class or a Variant uses the Option."""
    option_admin.delete_option(request.auth, option_id)
    return 204, None


@router.post(
    "/options/{option_id}/values",
    auth=requires(Perm.MANAGE_OPTIONS),
    operation_id="catalog_create_option_value",
    response={201: OptionValueOut},
)
def create_option_value(request, option_id: int, data: OptionValueIn):
    value = option_admin.create_value(request.auth, option_id, **data.dict())
    return 201, _value_out(value.pk, option_id)


@router.put(
    "/options/{option_id}/values/order",
    auth=requires(Perm.MANAGE_OPTIONS),
    operation_id="catalog_reorder_option_values",
    response=OptionOut,
)
def reorder_option_values(request, option_id: int, data: OptionValuesOrderIn):
    option_admin.reorder_values(request.auth, option_id, data.ids)
    return option_admin.option_dict(option_id)


@router.patch(
    "/option-values/{value_id}",
    auth=requires(Perm.MANAGE_OPTIONS),
    operation_id="catalog_update_option_value",
    response=OptionValueOut,
)
def update_option_value(request, value_id: int, data: OptionValuePatch):
    changes = data.model_dump(exclude_unset=True)
    value = option_admin.update_value(
        request.auth,
        value_id,
        hex_given="hex_code" in changes,
        **changes,
    )
    return _value_out(value.pk, value.option_id)


@router.delete(
    "/option-values/{value_id}",
    auth=requires(Perm.MANAGE_OPTIONS),
    operation_id="catalog_delete_option_value",
    response={204: None},
)
def delete_option_value(request, value_id: int):
    """Refused while a Variant or Photo uses the value: deactivate it instead."""
    option_admin.delete_value(request.auth, value_id)
    return 204, None
