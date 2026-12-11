"""Fill the Options from today's Colours, sizes and Variants (store-infra#316, #347).

Only if the store has Colours or Variants: a new installation gets no Options. Every
rule is copied here rather than imported: the Colour and size columns go away later,
and a new database must still run this migration.
"""

from django.db import migrations

# Size scheme -> (Option name, the whole list). The numeric scheme gets no Option, and
# neither does one-size: "Tek Ebat" disappears (store-infra#316).
SIZE_OPTIONS = {
    "letters": ("Beden", ["XS", "S", "M", "L", "XL", "XXL"]),
    "shoes": ("Numara", [str(n) for n in range(35, 43)]),
    "bra": (
        "Sütyen bedeni",
        [f"{band}{cup}" for band in range(70, 105, 5) for cup in "ABCD"],
    ),
}

TURKISH = "abcçdefgğhıijklmnoöprsştuüvyz"


def alphabetical(name):
    folded = name.replace("I", "ı").replace("İ", "i").lower()
    return [TURKISH.find(ch) if ch in TURKISH else 100 + ord(ch) for ch in folded]


def convert(apps, schema_editor):
    colour_model = apps.get_model("store_catalog", "Colour")
    variant_model = apps.get_model("store_catalog", "VariantProfile")
    if not (colour_model.objects.exists() or variant_model.objects.exists()):
        return
    option_model = apps.get_model("store_catalog", "Option")
    value_model = apps.get_model("store_catalog", "OptionValue")

    colour_option = option_model.objects.create(name="Renk", meaning="colour")
    colours = sorted(colour_model.objects.all(), key=lambda c: alphabetical(c.name))
    colour_values = {}
    for position, colour in enumerate(colours):
        colour_values[colour.pk] = value_model.objects.create(
            option=colour_option,
            name=colour.name,
            code=colour.code,
            hex_code=colour.hex_code,
            is_active=colour.is_active,
            sort_order=position,
        )

    size_options = {}
    size_values = {}
    for scheme, (name, sizes) in SIZE_OPTIONS.items():
        option = option_model.objects.create(name=name, meaning="size")
        size_options[scheme] = option
        for position, size in enumerate(sizes):
            size_values[option.pk, size] = value_model.objects.create(
                option=option,
                name=size,
                code=size,
                sort_order=position,
            )

    class_option_model = apps.get_model("store_catalog", "ClassOption")
    profile_model = apps.get_model("store_catalog", "ProductClassProfile")
    scheme_of_class = {}
    for profile in profile_model.objects.all():
        scheme_of_class[profile.product_class_id] = profile.size_scheme
        class_option_model.objects.create(
            product_class_id=profile.product_class_id,
            option=colour_option,
            position=0,
            changes_photos=True,
        )
        if profile.size_scheme in size_options:
            class_option_model.objects.create(
                product_class_id=profile.product_class_id,
                option=size_options[profile.size_scheme],
                position=1,
            )

    link_model = apps.get_model("store_catalog", "VariantOptionValue")
    links = []
    for variant in variant_model.objects.select_related("parent"):
        links.append(
            link_model(
                variant=variant,
                option=colour_option,
                value=colour_values[variant.colour_id],
            ),
        )
        option = size_options.get(scheme_of_class.get(variant.parent.product_class_id))
        if option is not None:
            value = size_values.get((option.pk, variant.size))
            if value is None:  # a size outside its scheme's list: keep it anyway
                value = value_model.objects.create(
                    option=option,
                    name=variant.size,
                    code=variant.size[:16],
                    sort_order=len(size_values),
                )
                size_values[option.pk, variant.size] = value
            links.append(link_model(variant=variant, option=option, value=value))
    link_model.objects.bulk_create(links, batch_size=500)

    photo_model = apps.get_model("store_catalog", "ProductPhoto")
    for colour_id, value in colour_values.items():
        photo_model.objects.filter(colour_id=colour_id).update(option_value=value)


class Migration(migrations.Migration):
    dependencies = [("store_catalog", "0045_options")]

    operations = [migrations.RunPython(convert, migrations.RunPython.noop)]
