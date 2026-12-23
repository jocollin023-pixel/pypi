from django.db import migrations


def enable(apps, schema_editor):
    apps.get_model("registry", "Repository").objects.filter(slug="npm", ecosystem="node", upstream_url="").update(
        upstream_url="https://registry.npmjs.org")


class Migration(migrations.Migration):
    dependencies = [("registry", "0003_repository_upstream_url")]
    operations = [migrations.RunPython(enable, migrations.RunPython.noop)]
