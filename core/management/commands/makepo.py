from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core import i18n


class Command(BaseCommand):
    help = ("Update locale/<language>/LC_MESSAGES/django.po with every translatable message in the templates and "
            "Python code: new messages are added untranslated, translations are kept, unused ones become "
            "obsolete (#~). No GNU gettext needed.")

    def add_arguments(self, parser):
        parser.add_argument("--check", action="store_true",
                            help="Change nothing; fail if a .po file is out of date or has untranslated messages.")

    def handle(self, *args, **options):
        found = i18n.extract()
        languages = [code for code, _ in settings.LANGUAGES if code != settings.LANGUAGE_CODE.split("-")[0]]
        base = settings.LOCALE_PATHS[0]
        problems = []
        for lang in languages:
            po = base / lang / "LC_MESSAGES" / i18n.PO_NAME
            if options["check"]:
                missing, untranslated = i18n.check(po, found)
                if missing:
                    problems.append(f"{lang}: {len(missing)} message(s) not in {po.name}, e.g. {missing[0]!r}")
                if untranslated:
                    problems.append(f"{lang}: {len(untranslated)} untranslated message(s), e.g. {untranslated[0]!r}")
                continue
            added, obsolete, untranslated = i18n.merge(po, lang, found)
            self.stdout.write(f"{po}: {len(found)} messages, {added} new, {obsolete} obsolete, "
                              f"{untranslated} untranslated")
        if problems:
            raise CommandError("\n".join(problems))
        if options["check"]:
            self.stdout.write(f"Translations are complete ({len(found)} messages).")
