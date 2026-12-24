from django.db import migrations

# A new version of another user's package, uploaded on the Upload page, now waits for approval instead of failing.
WORDING = [
    ('**Manage** page; maintainers can publish new versions too. Upload errors such as *403 not a maintainer* mean\nsomeone else owns the name: ask the owner to add you.\n', "**Manage** page; maintainers can publish new versions too. Upload errors such as *403 not a maintainer* mean\nsomeone else owns the name: ask the owner to add you.\n\nOn the site's **Upload** page a new version of someone else's package is not refused: it waits for an\nadministrator's approval, and npm and pip can't see it until it is approved.\n"),
    ('Packages that are already on the hub are shown as *already on the hub*, so uploading the same folder again is\nharmless.', 'Packages that are already on the hub are shown as *already on the hub*, so uploading the same folder again is\nharmless. A version of a package that someone else owns (for example an older `cookie` your project needs) is\nkept as *waiting for approval* until an administrator approves it.'),
]


def reword(apps, schema_editor):
    FAQ = apps.get_model("core", "FAQ")
    for entry in FAQ.objects.all():
        answer = entry.answer.replace("\r\n", "\n")
        new = answer
        for old, replacement in WORDING:
            if replacement.strip() not in new:
                new = new.replace(old.strip(), replacement.strip())   # stored answers are stripped
        if new != answer:
            entry.answer = new
            entry.save(update_fields=["answer"])


class Migration(migrations.Migration):
    dependencies = [("core", "0011_faq_installed_node")]
    operations = [migrations.RunPython(reword, migrations.RunPython.noop)]
