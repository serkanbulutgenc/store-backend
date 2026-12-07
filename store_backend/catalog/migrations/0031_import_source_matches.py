import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('catalogue', '0032_category_exclude_from_menu_category_long_description'),
        ('store_catalog', '0030_import_source'),
    ]

    operations = [
        migrations.AddField(
            model_name='importsource',
            name='category_matches',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name='importsource',
            name='colour_matches',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name='importsource',
            name='size_matches',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name='importsource',
            name='stock_mode',
            field=models.CharField(
                choices=[
                    ('theirs', 'Their stock (shown only)'),
                    ('mine', "My stock (replaces the shop's)"),
                ],
                default='theirs',
                max_length=8,
            ),
        ),
        migrations.AddField(
            model_name='importsource',
            name='price_markup',
            field=models.DecimalField(
                blank=True, decimal_places=2, max_digits=5, null=True
            ),
        ),
        migrations.AddField(
            model_name='importsource',
            name='price_round',
            field=models.PositiveSmallIntegerField(default=1),
        ),
        migrations.AddField(
            model_name='importsource',
            name='default_product_class',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='+',
                to='catalogue.productclass',
            ),
        ),
    ]
