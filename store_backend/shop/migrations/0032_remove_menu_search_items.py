from django.db import migrations


def forwards(apps, schema_editor):
    """The Legal page search is gone with the built-in page that opened it. Delete those
    Menu items; an item under one (a page link, say) moves up to where it was."""
    items = apps.get_model("shop", "MenuItem").objects
    for search in items.filter(builtin="legal_search").order_by("pk"):
        items.filter(parent=search).update(parent=search.parent_id)
        search.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("shop", "0031_static_page_lifecycle_data"),
    ]

    operations = [
        # Deleted items cannot come back.
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
