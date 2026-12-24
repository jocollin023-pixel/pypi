from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Core"

    def ready(self):
        # Translations live in locale/<lang>/LC_MESSAGES/django.po; compile changed ones to .mo for Django.
        import logging

        from . import i18n
        try:
            for lang, n in i18n.compile_all():
                logging.getLogger(__name__).info("Compiled %s translations (%d messages)", lang, n)
        except (OSError, ValueError) as exc:   # a broken .po must not stop the hub: English is shown instead
            logging.getLogger(__name__).error("Could not compile translations: %s", exc)
