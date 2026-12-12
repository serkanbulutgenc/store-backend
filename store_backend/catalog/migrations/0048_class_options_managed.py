from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("store_catalog", "0047_variant_old_columns_relaxed")]

    operations = [
        migrations.AddField(
            model_name="productclassprofile",
            name="options_managed",
            field=models.BooleanField(default=False),
        ),
    ]
