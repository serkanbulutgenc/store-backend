"""Carry each Import source's colour and size mapping over to Options (store-infra#354).

`mapping["colour"]` and `mapping["size"]` (the file path of each) become one
`option:<id>` path per Option of that meaning, and `colour_matches` / `size_matches`
become `option_matches` (Option id -> file value -> Option value id). A colour matches
the Renk value with its SKU code; a size matches the value of that name in each size
Option. Entries with no counterpart are dropped: the preview shows them unmatched. The
old columns stay, unread, until they are removed.
"""

from django.db import migrations, models


def carry_over(apps, schema_editor):
    source_model = apps.get_model("store_catalog", "ImportSource")
    option_model = apps.get_model("store_catalog", "Option")
    colour_model = apps.get_model("store_catalog", "Colour")
    value_model = apps.get_model("store_catalog", "OptionValue")
    colour_options = list(option_model.objects.filter(meaning="colour"))
    size_options = list(option_model.objects.filter(meaning="size"))
    colour_codes = dict(colour_model.objects.values_list("pk", "code"))
    for source in source_model.objects.all():
        mapping = dict(source.mapping)
        matches = {}
        for old, options in (("colour", colour_options), ("size", size_options)):
            path = mapping.pop(old, None)
            if path:
                for option in options:
                    mapping[f"option:{option.pk}"] = path
        for option in colour_options:
            found = {}
            for file_value, colour_id in source.colour_matches.items():
                value = value_model.objects.filter(
                    option=option,
                    code=colour_codes.get(colour_id, ""),
                ).first()
                if value is not None:
                    found[file_value] = value.pk
            if found:
                matches[str(option.pk)] = found
        for option in size_options:
            found = {}
            for file_value, size in source.size_matches.items():
                value = value_model.objects.filter(
                    option=option,
                    name__iexact=size,
                ).first()
                if value is not None:
                    found[file_value] = value.pk
            if found:
                matches[str(option.pk)] = found
        source.mapping = mapping
        source.option_matches = matches
        source.save(update_fields=["mapping", "option_matches"])


class Migration(migrations.Migration):
    dependencies = [("store_catalog", "0048_class_options_managed")]

    operations = [
        migrations.AddField(
            model_name="importsource",
            name="option_matches",
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
        migrations.RunPython(carry_over, migrations.RunPython.noop),
    ]
