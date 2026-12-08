from django.db import migrations
from django.db import models

# The steps as they were when this ran; the live list is in `services.import_sources`.
STEPS = (5, 10, 15, 30, 45, 60, 120, 180, 240, 360, 480, 720, 1080, 1440, 2160, 2880)


def to_minutes(apps, schema_editor):
    """Round up, so nothing is fetched more often than the Owner chose."""
    ImportSource = apps.get_model("store_catalog", "ImportSource")
    for source in ImportSource.objects.exclude(fetch_every_hours=None):
        wanted = source.fetch_every_hours * 60
        source.fetch_every_minutes = next((s for s in STEPS if s >= wanted), STEPS[-1])
        source.save(update_fields=["fetch_every_minutes"])


class Migration(migrations.Migration):
    """`fetch_every_hours` stays in the database for one release (rollback)."""

    dependencies = [("store_catalog", "0040_retire_suppliers")]

    operations = [
        migrations.AddField(
            model_name="importsource",
            name="fetch_every_minutes",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.RunPython(to_minutes, migrations.RunPython.noop),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(
                    model_name="importsource",
                    name="fetch_every_hours",
                ),
            ],
        ),
    ]
