from django.db import migrations

# Accounts no longer have an email address, so password resets go through an administrator.
WORDING = [
    ('To sign up, use **Register** in the top bar. An email address is optional; it is only used for password resets.\n',
     "To sign up, use **Register** in the top bar and enter a **user ID**, your **name**, your **phone number** and a\npassword. The user ID is your identity on the hub: you log in with it and it is shown on your packages and posts.\nIt may contain only English letters and numbers (A-Z, a-z, 0-9) and can't be changed later.\n"),
    ('Use **Forgot your password?** on the login page to get a reset link by email. If your account has no email\naddress, or the email never arrives, ask an administrator to reset your password.\n',
     'Ask an administrator to reset it: they can set a new password from your account page in the admin console.\nAfter logging in, change it to one only you know under **Security** on your profile.\n'),
]


def reword(apps, schema_editor):
    FAQ = apps.get_model("core", "FAQ")
    for entry in FAQ.objects.all():
        answer = entry.answer.replace("\r\n", "\n")
        new = answer
        for old, replacement in WORDING:
            new = new.replace(old.strip(), replacement.strip())   # stored answers are stripped
        if new != answer:
            entry.answer = new
            entry.save(update_fields=["answer"])


class Migration(migrations.Migration):
    dependencies = [("core", "0009_api_key_wording")]
    operations = [migrations.RunPython(reword, migrations.RunPython.noop)]
