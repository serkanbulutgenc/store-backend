from django.db import migrations


def delete_permission(apps, schema_editor):
    """Django never removes a permission that left a model; the grants go with it."""
    apps.get_model("auth", "Permission").objects.filter(
        content_type__app_label="staff",
        codename="manage_suppliers",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("staff", "0025_retire_manage_suppliers_permission")]

    operations = [
        migrations.RunPython(delete_permission, migrations.RunPython.noop),
    ]
