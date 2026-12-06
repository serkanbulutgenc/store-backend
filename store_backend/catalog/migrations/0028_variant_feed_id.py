import uuid

from django.db import migrations, models

import store_backend.catalog.models


def give_every_variant_a_feed_id(apps, schema_editor):
    Variant = apps.get_model("store_catalog", "VariantProfile")
    for variant in Variant.objects.filter(feed_id__isnull=True).iterator():
        variant.feed_id = uuid.uuid4().hex
        variant.save(update_fields=["feed_id"])


class Migration(migrations.Migration):
    dependencies = [
        ("store_catalog", "0027_category_google_category"),
    ]

    operations = [
        migrations.AddField(
            model_name="variantprofile",
            name="feed_id",
            field=models.CharField(editable=False, max_length=32, null=True),
        ),
        migrations.RunPython(give_every_variant_a_feed_id, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="variantprofile",
            name="feed_id",
            field=models.CharField(
                default=store_backend.catalog.models.new_feed_id,
                editable=False,
                max_length=32,
                unique=True,
            ),
        ),
    ]
