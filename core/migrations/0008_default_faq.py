from django.db import migrations


def create_defaults(apps, schema_editor):
    from core.faq_defaults import DEFAULT_FAQ

    FAQ = apps.get_model("core", "FAQ")
    if FAQ.objects.exists():
        return
    FAQ.objects.bulk_create([
        FAQ(section=section, question=question, answer=answer.strip(), order=(i + 1) * 10)
        for i, (section, question, answer) in enumerate(DEFAULT_FAQ)
    ])


class Migration(migrations.Migration):
    dependencies = [("core", "0007_faq")]

    operations = [migrations.RunPython(create_defaults, migrations.RunPython.noop)]
