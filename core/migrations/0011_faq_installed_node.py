from django.db import migrations

QUESTION = "How do I upload Node packages I already installed (node_modules)?"


def add_question(apps, schema_editor):
    """Add the new default question to hubs that already have their FAQ, after the Node publishing question."""
    from core.faq_defaults import DEFAULT_FAQ

    FAQ = apps.get_model("core", "FAQ")
    if not FAQ.objects.exists() or FAQ.objects.filter(question=QUESTION).exists():
        return
    section, question, answer = next(e for e in DEFAULT_FAQ if e[1] == QUESTION)
    after = FAQ.objects.filter(question="How do I publish a Node package?").first()
    if after is not None:
        order = after.order + 1   # defaults are 10 apart; ties are sorted by id, so it still comes next
    else:
        order = (FAQ.objects.order_by("-order").values_list("order", flat=True).first() or 0) + 10
    FAQ.objects.create(section=section, question=question, answer=answer.strip(), order=order)


def remove_question(apps, schema_editor):
    apps.get_model("core", "FAQ").objects.filter(question=QUESTION).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0010_faq_no_email")]
    operations = [migrations.RunPython(add_question, remove_question)]
