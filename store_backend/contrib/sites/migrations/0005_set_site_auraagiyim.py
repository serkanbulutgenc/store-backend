"""The shop's domain and public name, which allauth puts in account emails."""

from django.conf import settings
from django.db import migrations


def _set_site(apps, domain, name):
    Site = apps.get_model("sites", "Site")
    Site.objects.filter(id=settings.SITE_ID).update(domain=domain, name=name)


def forward(apps, schema_editor):
    _set_site(apps, "auraagiyim.com", "Auraa Giyim")


def backward(apps, schema_editor):
    _set_site(apps, "auratekstil.com", "Aura Tekstil Store")


class Migration(migrations.Migration):
    dependencies = [("sites", "0004_alter_options_ordering_domain")]

    operations = [migrations.RunPython(forward, backward)]
