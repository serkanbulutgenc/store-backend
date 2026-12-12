"""The schema for a Variant's options, as a screen shows them."""

from ninja import Field
from ninja import Schema


class VariantOptionOut(Schema):
    name: str
    value: str
    hex_code: str | None = Field(
        None,
        description="The swatch; a colour Option's values only.",
    )


class VariantValueOut(VariantOptionOut):
    """The same for the Dashboard, which also needs the IDs to edit by."""

    option_id: int
    value_id: int
    meaning: str = Field(description="colour, size, material, pattern or empty.")
