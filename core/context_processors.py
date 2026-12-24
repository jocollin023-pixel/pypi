from functools import lru_cache

from django.utils.translation import get_language, gettext

from .models import SiteSettings, TrafficAlert


@lru_cache(maxsize=1)
def _js_msgids():
    from . import i18n
    return tuple(i18n.js_msgids())


def js_strings():
    """Translations of the scripts' messages (hub.js t("...")) in the active language, for base.html."""
    if (get_language() or "en").split("-")[0] == "en":
        return {}
    return {m: gettext(m) for m in _js_msgids() if gettext(m) != m}


def site(request):
    from registry import filetypes
    ctx = {"site": SiteSettings.get(),
           "file_types": {"accept": filetypes.ACCEPT_ATTR, "python": filetypes.PYTHON_EXT_TEXT,
                          "node": filetypes.NODE_EXT_TEXT},
           "js_strings": js_strings()}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        ctx["open_alert_count"] = TrafficAlert.objects.filter(acknowledged=False).count()
        from registry.models import PackageVersion
        ctx["pending_upload_count"] = PackageVersion.objects.filter(approved=False).count()
    return ctx
