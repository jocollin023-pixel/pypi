from django.core.management.base import BaseCommand

from core import i18n


class Command(BaseCommand):
    help = ("Compile locale/*/LC_MESSAGES/django.po to .mo (the hub also does this by itself at startup when a "
            ".po file has changed). No GNU gettext needed.")

    def handle(self, *args, **options):
        for lang, n in i18n.compile_all(force=True):
            self.stdout.write(f"{lang}: {n} translated messages compiled")
