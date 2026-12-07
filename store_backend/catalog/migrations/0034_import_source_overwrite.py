from django.db import migrations, models

import store_backend.catalog.models


class Migration(migrations.Migration):

    dependencies = [
        ('store_catalog', '0033_import_run_photos'),
    ]

    operations = [
        migrations.AddField(
            model_name='importsource',
            name='overwrite',
            field=models.JSONField(
                blank=True,
                default=store_backend.catalog.models.default_overwrite,
            ),
        ),
    ]
