from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    """The code stops using Suppliers; the table and columns stay for one release.

    A rollback restarts the previous release on this schema (see the runbook), so
    nothing is dropped here. A later migration drops them.
    """

    dependencies = [("store_catalog", "0039_import_source_fetch_every_hours")]

    operations = [
        # NOT NULL with no database default: new Products could not be saved.
        migrations.AlterField(
            model_name="productprofile",
            name="supplier_code",
            field=models.CharField(blank=True, db_default="", max_length=64),
        ),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(model_name="productprofile", name="supplier"),
                migrations.RemoveField(
                    model_name="productprofile",
                    name="supplier_code",
                ),
                migrations.DeleteModel(name="Supplier"),
            ],
        ),
    ]
