"""Static pages get a working title and text and an approval status, and the Owner may
create more than the Required ones. 0031 fills them in for the pages that exist."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import store_backend.shop.models


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0029_static_page_data"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name="staticpage",
            name="key",
            field=models.CharField(default=store_backend.shop.models.new_page_key, max_length=40, unique=True),
        ),
        migrations.AddField(
            model_name="staticpage",
            name="status",
            field=models.CharField(choices=[("draft", "Draft"), ("pending_approval", "Pending approval"), ("published", "Published"), ("unpublished", "Unpublished")], default="draft", max_length=16),
        ),
        migrations.AddField(
            model_name="staticpage",
            name="published_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="staticpage",
            name="submitted_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="staticpage",
            name="submitted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="staticpage",
            name="rejection_reason",
            field=models.CharField(blank=True, max_length=500),
        ),
        migrations.AddField(
            model_name="staticpage",
            name="title",
            field=models.CharField(default="", max_length=200),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="staticpage",
            name="body",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="staticpage",
            name="updated_at",
            field=models.DateTimeField(auto_now=True),
        ),
        migrations.AddField(
            model_name="staticpageslug",
            name="was_published",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="staticpageslug",
            name="page",
            field=models.CharField(max_length=40),
        ),
        migrations.AlterField(
            model_name="staticpageversion",
            name="page",
            field=models.CharField(max_length=40),
        ),
    ]
