"""The old colour and size columns no longer identify a Variant (store-infra#352):
its values of the class's Options do, and the service keeps them unique."""

import django.db.models.deletion
from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [
        ("store_catalog", "0046_fill_options"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="variantprofile",
            name="catalog_variant_unique",
        ),
        migrations.AlterField(
            model_name="variantprofile",
            name="colour",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="store_catalog.colour",
            ),
        ),
        migrations.AlterField(
            model_name="variantprofile",
            name="size",
            field=models.CharField(blank=True, max_length=16),
        ),
        migrations.AlterField(
            model_name="productphoto",
            name="alt_text",
            field=models.CharField(
                blank=True,
                help_text="Empty means product name and the value it shows.",
                max_length=255,
            ),
        ),
    ]
