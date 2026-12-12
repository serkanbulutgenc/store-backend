from django.contrib.auth.management import create_permissions
from django.db import migrations


def grant_to_owner(apps, schema_editor):
    app_config = apps.get_app_config("staff")
    app_config.models_module = True
    create_permissions(app_config, apps=apps, verbosity=0)
    app_config.models_module = None
    Permission = apps.get_model("auth", "Permission")
    perm = Permission.objects.get(
        content_type__app_label="staff",
        codename="manage_options",
    )
    apps.get_model("auth", "Group").objects.get(name="Owner").permissions.add(perm)


def revoke(apps, schema_editor):
    apps.get_model("auth", "Permission").objects.filter(
        content_type__app_label="staff",
        codename="manage_options",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("staff", "0026_delete_manage_suppliers_permission")]

    operations = [
        migrations.AlterModelOptions(
            name="dashboard",
            options={
                "default_permissions": (),
                "managed": False,
                "permissions": [
                    ("view_orders", "View orders"),
                    ("manage_orders", "Manage orders"),
                    ("mark_paid", "Mark paid"),
                    ("view_products", "View products"),
                    ("manage_products", "Manage products"),
                    ("manage_product_photos", "Manage product photos"),
                    ("adjust_stock", "Adjust stock"),
                    ("manage_categories", "Manage categories"),
                    ("manage_brands", "Manage brands"),
                    ("view_customers", "View customers"),
                    ("manage_invoices", "Manage invoices"),
                    ("edit_collections", "Edit collections"),
                    ("edit_banners", "Edit banners"),
                    ("edit_static_pages", "Edit static pages"),
                    ("edit_homepage", "Edit homepage"),
                    ("edit_campaign_pages", "Edit campaign pages"),
                    ("edit_contact", "Edit contact"),
                    ("manage_settings", "Manage settings"),
                    ("manage_staff_users", "Manage staff users"),
                    ("manage_colours", "Manage colours"),
                    ("manage_options", "Manage options"),
                    ("view_cost_prices", "View cost prices"),
                    ("archive_products", "Archive products"),
                    ("record_refunds", "Record refunds"),
                    ("cancel_paid_orders", "Cancel paid orders"),
                    ("manage_account_deletions", "Manage account deletions"),
                    ("export_accountant_csv", "Export accountant csv"),
                    ("view_audit_log", "View audit log"),
                    ("import_catalogue", "Import catalogue"),
                    ("manage_static_pages", "Manage static pages"),
                    ("manage_product_classes", "Manage product classes"),
                    ("manage_attributes", "Manage attributes"),
                    ("restructure_categories", "Restructure categories"),
                    ("delete_catalogue", "Delete catalogue"),
                    ("manage_vouchers", "Manage vouchers"),
                    ("manage_menus", "Manage menus"),
                    ("manage_collections", "Manage collections"),
                    ("manage_campaigns", "Manage campaigns"),
                    ("manage_banners", "Manage banners"),
                    ("manage_campaign_pages", "Manage campaign pages"),
                    ("manage_contact", "Manage contact"),
                    ("manage_homepage", "Manage homepage"),
                ],
            },
        ),
        migrations.RunPython(grant_to_owner, revoke),
    ]
