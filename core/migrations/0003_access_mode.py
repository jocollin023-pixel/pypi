from django.db import migrations, models


def forwards(apps, schema_editor):
    SiteSettings = apps.get_model("core", "SiteSettings")
    for s in SiteSettings.objects.all():
        s.access_mode = "public" if s.anonymous_downloads else "downloads"
        s.save(update_fields=["access_mode"])


def backwards(apps, schema_editor):
    SiteSettings = apps.get_model("core", "SiteSettings")
    for s in SiteSettings.objects.all():
        s.anonymous_downloads = s.access_mode == "public"
        s.save(update_fields=["anonymous_downloads"])


class Migration(migrations.Migration):
    dependencies = [("core", "0002_site_settings")]

    operations = [
        migrations.AddField(
            model_name="sitesettings",
            name="access_mode",
            field=models.CharField(
                choices=[
                    ("public", "Public: anyone can browse and download"),
                    ("downloads", "Login required to download (browsing stays public)"),
                    ("private", "Login required for everything (web pages, indexes and downloads)"),
                ],
                default="public",
                help_text="Whether visitors must log in (web) or present an API token (pip / npm). "
                          "Private repositories always require authentication.",
                max_length=12,
                verbose_name="authentication",
            ),
        ),
        migrations.RunPython(forwards, backwards),
        migrations.RemoveField(model_name="sitesettings", name="anonymous_downloads"),
    ]
