from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [
        ("store_catalog", "0041_import_source_fetch_every_minutes"),
    ]

    operations = [
        migrations.AddField(
            model_name="brand",
            name="own_brand",
            field=models.BooleanField(db_default=False, default=False),
        ),
    ]
