from django.db import migrations


DEFAULT_TYPES = [
    ("Grocery", "grocery", "Grocery and everyday essentials"),
    ("Retail Store", "retail-store", "General retail business"),
    ("Restaurant", "restaurant", "Restaurant or food service"),
    ("Pharmacy", "pharmacy", "Pharmacy and healthcare retail"),
    ("Other", "other", "Other business type"),
]


def seed_business_types(apps, schema_editor):
    business_type = apps.get_model("businesses", "BusinessType")
    for name, slug, description in DEFAULT_TYPES:
        business_type.objects.get_or_create(
            slug=slug,
            defaults={"name": name, "description": description, "is_active": True},
        )


class Migration(migrations.Migration):
    dependencies = [
        ("businesses", "0001_initial"),
    ]

    operations = [migrations.RunPython(seed_business_types, migrations.RunPython.noop)]
