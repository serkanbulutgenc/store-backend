"""The site record, which account emails take the shop's name and domain from."""

import pytest
from django.conf import settings
from django.contrib.sites.models import Site


@pytest.mark.django_db
def test_a_migrated_database_names_the_shop():
    site = Site.objects.get(id=settings.SITE_ID)

    assert (site.domain, site.name) == ("auraagiyim.com", "Auraa Giyim")
