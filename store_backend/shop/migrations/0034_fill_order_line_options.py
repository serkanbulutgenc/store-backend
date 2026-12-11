"""Give Order lines placed before this release their colour and size, as they read now.

The naming is copied here rather than imported from `services.line_options`: the Colour
and size models go away later, and a new database must still run this migration.
"""

from django.db import migrations

SIZE_OPTION_NAMES = {"shoes": "Numara", "bra": "Sütyen bedeni"}


def fill(apps, schema_editor):
    option_model = apps.get_model("shop", "OrderLineOption")
    lines = (
        apps.get_model("order", "Line")
        .objects.filter(
            product__variant_profile__isnull=False,
            saved_options__isnull=True,
        )
        .select_related(
            "product__variant_profile__colour",
            "product__parent__product_class__profile",
        )
    )
    options = []
    for line in lines.iterator(chunk_size=500):
        variant = line.product
        profile = variant.variant_profile
        scheme = variant.parent.product_class.profile.size_scheme
        found = (
            ("Renk", profile.colour.name, "colour"),
            (SIZE_OPTION_NAMES.get(scheme, "Beden"), profile.size, "size"),
        )
        options += [
            option_model(
                line=line,
                position=position,
                name=name,
                value=value,
                meaning=meaning,
            )
            for position, (name, value, meaning) in enumerate(found)
        ]
    option_model.objects.bulk_create(options, batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("shop", "0033_order_line_option"),
        ("store_catalog", "0044_drop_supplier_and_fetch_hours"),
    ]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
