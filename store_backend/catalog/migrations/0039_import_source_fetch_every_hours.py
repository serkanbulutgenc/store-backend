from django.db import migrations
from django.db import models

HOURS = {"hourly": 1, "daily": 24}


def to_hours(apps, schema_editor):
    ImportSource = apps.get_model("store_catalog", "ImportSource")
    for schedule, hours in HOURS.items():
        ImportSource.objects.filter(fetch_schedule=schedule).update(
            fetch_every_hours=hours,
        )


class Migration(migrations.Migration):
    dependencies = [("store_catalog", "0038_import_run_trigger_and_waiting")]

    operations = [
        migrations.AddField(
            model_name="importsource",
            name="fetch_every_hours",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.RunPython(to_hours, migrations.RunPython.noop),
        migrations.RemoveField(model_name="importsource", name="fetch_schedule"),
    ]
