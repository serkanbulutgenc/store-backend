from django.db import migrations

# Frozen here so this migration keeps meaning what it meant, whatever the model file says.
REQUIRED = (
    "distance_sales_contract",
    "pre_information_form",
    "returns_withdrawal",
    "privacy_notice",
    "delivery_shipping",
    "payment_methods",
    "about_contact",
)


def forwards(apps, schema_editor):
    page_model = apps.get_model("shop", "StaticPage")
    page_model.objects.bulk_create(
        page_model(key=key, is_required=True) for key in REQUIRED
    )
    items = apps.get_model("shop", "MenuItem").objects
    items.filter(target_type="legal_page").update(target_type="static_page")


def backwards(apps, schema_editor):
    apps.get_model("shop", "StaticPage").objects.all().delete()
    items = apps.get_model("shop", "MenuItem").objects
    items.filter(target_type="static_page").update(target_type="legal_page")


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0028_static_page_names"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
