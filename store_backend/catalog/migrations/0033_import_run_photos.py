from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('store_catalog', '0032_imported_items_and_runs'),
    ]

    operations = [
        migrations.AddField(
            model_name='importrun',
            name='photo_jobs',
            field=models.JSONField(default=list),
        ),
        migrations.AddField(
            model_name='importrun',
            name='photo_offset',
            field=models.PositiveIntegerField(default=0),
        ),
    ]
