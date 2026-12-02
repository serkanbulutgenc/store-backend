"""Legal pages become Static pages (ADR 0013). Everything is renamed in place, so every
row stays; 0029 moves the values that say the old name."""

from django.db import migrations, models

KEYS = [("distance_sales_contract", "distance_sales_contract"), ("pre_information_form", "pre_information_form"), ("returns_withdrawal", "returns_withdrawal"), ("privacy_notice", "privacy_notice"), ("delivery_shipping", "delivery_shipping"), ("payment_methods", "payment_methods"), ("about_contact", "about_contact")]


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0027_drop_retired_settings_columns"),
    ]

    operations = [
        migrations.CreateModel(
            name="StaticPage",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.CharField(max_length=40, unique=True)),
                ("is_required", models.BooleanField(default=False, help_text="One of the pages the shop must always have (ADR 0013).")),
            ],
        ),
        migrations.RemoveConstraint(model_name="legalpageversion", name="legal_page_version_unique"),
        migrations.RemoveConstraint(model_name="legalpageslug", name="shop_legal_slug_one_current_per_page"),
        migrations.RenameModel(old_name="LegalPageVersion", new_name="StaticPageVersion"),
        migrations.RenameModel(old_name="LegalPageSlug", new_name="StaticPageSlug"),
        migrations.AddConstraint(
            model_name="staticpageversion",
            constraint=models.UniqueConstraint(fields=("page", "version"), name="static_page_version_unique"),
        ),
        migrations.AddConstraint(
            model_name="staticpageslug",
            constraint=models.UniqueConstraint(condition=models.Q(("is_current", True)), fields=("page",), name="shop_static_slug_one_current_per_page"),
        ),
        migrations.RenameField(model_name="consentrecord", old_name="legal_versions", new_name="required_page_versions"),
        migrations.AlterField(
            model_name="consentrecord",
            name="required_page_versions",
            field=models.JSONField(help_text="Version of every Required page current at placement."),
        ),
        migrations.RenameField(model_name="menuitem", old_name="legal_page", new_name="static_page"),
        migrations.AlterField(
            model_name="menuitem",
            name="target_type",
            field=models.CharField(choices=[("category", "Kategori"), ("static_page", "Sayfa"), ("product", "Ürün"), ("brand", "Marka"), ("collection", "Koleksiyon"), ("campaign_page", "Kampanya sayfası"), ("builtin", "Hazır sayfa"), ("url", "Özel bağlantı"), ("group", "Grup başlığı")], max_length=20),
        ),
    ]
