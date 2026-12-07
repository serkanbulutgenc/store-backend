from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('store_catalog', '0034_import_source_overwrite'),
    ]

    operations = [
        migrations.AlterField(
            model_name='importrun',
            name='status',
            field=models.CharField(
                choices=[
                    ('queued', 'Queued'),
                    ('running', 'Running'),
                    ('done', 'Done'),
                    ('failed', 'Failed'),
                    ('stopped', 'Stopped by the safety brake'),
                ],
                default='queued',
                max_length=8,
            ),
        ),
        migrations.AddField(
            model_name='importrun',
            name='stopped_reasons',
            field=models.JSONField(default=list),
        ),
        migrations.AddField(
            model_name='importrun',
            name='missing',
            field=models.JSONField(default=list),
        ),
    ]
