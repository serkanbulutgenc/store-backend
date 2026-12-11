import django.db.models.deletion
from django.db import migrations
from django.db import models


class Migration(migrations.Migration):
    dependencies = [
        ("order", "__first__"),
        ("shop", "0032_remove_menu_search_items"),
    ]

    operations = [
        migrations.CreateModel(
            name="OrderLineOption",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("position", models.PositiveSmallIntegerField()),
                ("name", models.CharField(max_length=128)),
                ("value", models.CharField(max_length=128)),
                (
                    "meaning",
                    models.CharField(
                        blank=True,
                        choices=[("colour", "Renk"), ("size", "Beden")],
                        max_length=16,
                    ),
                ),
                (
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="saved_options",
                        to="order.line",
                    ),
                ),
            ],
            options={
                "ordering": ["position"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("line", "position"),
                        name="one_saved_option_per_line_position",
                    )
                ],
            },
        ),
    ]
