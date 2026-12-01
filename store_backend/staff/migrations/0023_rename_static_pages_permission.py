from django.db import migrations

OLD = ("manage_legal_pages", "Manage legal pages")
NEW = ("manage_static_pages", "Manage static pages")


def rename(apps, old, new):
    """Change the permission's own row, so every role and user holding it keeps it."""
    apps.get_model("auth", "Permission").objects.filter(
        content_type__app_label="staff",
        codename=old[0],
    ).update(codename=new[0], name=new[1])


def forwards(apps, schema_editor):
    rename(apps, OLD, NEW)


def backwards(apps, schema_editor):
    rename(apps, NEW, OLD)


class Migration(migrations.Migration):

    dependencies = [
        ("staff", "0022_edit_homepage_permission"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='dashboard',
            options={'default_permissions': (), 'managed': False, 'permissions': [('view_orders', 'View orders'), ('manage_orders', 'Manage orders'), ('mark_paid', 'Mark paid'), ('view_products', 'View products'), ('manage_products', 'Manage products'), ('manage_product_photos', 'Manage product photos'), ('adjust_stock', 'Adjust stock'), ('manage_categories', 'Manage categories'), ('manage_brands', 'Manage brands'), ('view_customers', 'View customers'), ('manage_invoices', 'Manage invoices'), ('edit_collections', 'Edit collections'), ('edit_banners', 'Edit banners'), ('edit_homepage', 'Edit homepage'), ('edit_campaign_pages', 'Edit campaign pages'), ('edit_contact', 'Edit contact'), ('manage_settings', 'Manage settings'), ('manage_staff_users', 'Manage staff users'), ('manage_colours', 'Manage colours'), ('view_cost_prices', 'View cost prices'), ('manage_suppliers', 'Manage suppliers'), ('archive_products', 'Archive products'), ('record_refunds', 'Record refunds'), ('cancel_paid_orders', 'Cancel paid orders'), ('manage_account_deletions', 'Manage account deletions'), ('export_accountant_csv', 'Export accountant csv'), ('view_audit_log', 'View audit log'), ('import_catalogue', 'Import catalogue'), ('manage_static_pages', 'Manage static pages'), ('manage_product_classes', 'Manage product classes'), ('manage_attributes', 'Manage attributes'), ('restructure_categories', 'Restructure categories'), ('delete_catalogue', 'Delete catalogue'), ('manage_vouchers', 'Manage vouchers'), ('manage_menus', 'Manage menus'), ('manage_collections', 'Manage collections'), ('manage_campaigns', 'Manage campaigns'), ('manage_banners', 'Manage banners'), ('manage_campaign_pages', 'Manage campaign pages'), ('manage_contact', 'Manage contact'), ('manage_homepage', 'Manage homepage')]},
        ),
        migrations.RunPython(forwards, backwards),
    ]
