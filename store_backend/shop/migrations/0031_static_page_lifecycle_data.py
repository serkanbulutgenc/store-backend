from django.db import migrations

# Frozen here so this migration keeps meaning what it meant, whatever the code says.
RESERVED = frozenset(
    "admin api ara collections hesap iletisim kampanyalar kategori media odeme search "
    "sepet siparis-onayi siparis-takip stok-bildirimi urun yasal".split(),
)


def _free_slug(slugs, base):
    candidate, number = base, 1
    while candidate in RESERVED or slugs.filter(slug=candidate).exists():
        number += 1
        suffix = f"-{number}"
        candidate = base[: 100 - len(suffix)].rstrip("-") + suffix
    return candidate


def forwards(apps, schema_editor):
    """Every page that exists is live: it takes its newest text and is published, and
    all its addresses have been public. A current address the Storefront now uses gets
    a suffix; the old one stays, so `/yasal/<old>` still redirects."""
    slugs = apps.get_model("shop", "StaticPageSlug").objects
    versions = apps.get_model("shop", "StaticPageVersion").objects
    for page in apps.get_model("shop", "StaticPage").objects.all():
        latest = versions.filter(page=page.key).order_by("-version").first()
        if latest is None:
            continue
        # Trimmed as a save trims, so saving it unchanged is seen as no change.
        page.title, page.body = latest.title.strip(), latest.body.strip()
        page.status, page.published_at = "published", latest.created_at
        page.save()
    slugs.update(was_published=True)
    for row in slugs.filter(is_current=True, slug__in=RESERVED).order_by("id"):
        new = _free_slug(slugs, row.slug)
        row.is_current = False
        row.save(update_fields=["is_current"])
        slugs.create(page=row.page, slug=new, is_current=True, was_published=True)


class Migration(migrations.Migration):

    dependencies = [
        ("shop", "0030_static_page_lifecycle"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
