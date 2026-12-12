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
