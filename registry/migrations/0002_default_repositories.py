from django.db import migrations


def create_defaults(apps, schema_editor):
    Repository = apps.get_model("registry", "Repository")
    Repository.objects.get_or_create(slug="pypi", defaults={
        "name": "Python packages", "ecosystem": "python",
        "description": "Default Python package index (wheels and source distributions)."})
    Repository.objects.get_or_create(slug="npm", defaults={
        "name": "Node packages", "ecosystem": "node", "description": "Default npm registry."})


class Migration(migrations.Migration):
    dependencies = [("registry", "0001_initial")]
    operations = [migrations.RunPython(create_defaults, migrations.RunPython.noop)]
