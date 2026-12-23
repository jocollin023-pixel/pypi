from django.db import migrations

CATEGORIES = [
    ("announcements", "Announcements", "News from the administrators.", 0, True),
    ("general", "General discussion", "Anything about the hub and packaging.", 1, False),
    ("python", "Python packages", "pip, wheels, twine and Python packaging questions.", 2, False),
    ("node", "Node packages", "npm, publishing and Node.js packaging questions.", 3, False),
    ("help", "Help & support", "Problems installing or publishing? Ask here.", 4, False),
]


def create(apps, schema_editor):
    Category = apps.get_model("forum", "Category")
    for slug, name, desc, order, staff_only in CATEGORIES:
        Category.objects.get_or_create(slug=slug, defaults={
            "name": name, "description": desc, "order": order, "staff_only_posting": staff_only})


class Migration(migrations.Migration):
    dependencies = [("forum", "0001_initial")]
    operations = [migrations.RunPython(create, migrations.RunPython.noop)]
