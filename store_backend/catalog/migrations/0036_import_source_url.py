from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('store_catalog', '0035_import_run_stopped_and_missing'),
    ]

    operations = [
        migrations.AddField(
            model_name='importsource',
            name='url',
            field=models.CharField(blank=True, max_length=2000),
        ),
    ]
