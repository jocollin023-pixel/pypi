from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponse, JsonResponse
from django.utils.translation import gettext as _
from django.shortcuts import redirect

from .models import BlockedIP, SiteSettings


def get_client_ip(request):
    if settings.TRUST_X_FORWARDED_FOR:
        fwd = request.META.get("HTTP_X_FORWARDED_FOR")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


class ClientIPMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.client_ip = get_client_ip(request)
        return self.get_response(request)


class IPBlockMiddleware:
    """Refuse every request from IPs blocked with scope 'all'.

    Download-only blocks are enforced in registry.services.check_download.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if BlockedIP.match(request.client_ip) == BlockedIP.SCOPE_ALL:
            if request.path.startswith(("/node/", "/npm/")):
                return JsonResponse({"error": _("Your IP address has been blocked.")}, status=403)
            return HttpResponse(
                "403 Forbidden: your IP address has been blocked by the administrators.",
                status=403,
                content_type="text/plain",
            )
        return self.get_response(request)


class LoginRequiredMiddleware:
    """When the admins set access to 'private', every web page requires login.

    Registry/API endpoints are excluded here because they authenticate with API keys and answer
    401 themselves (see registry.services.check_read / check_download).
    """

    OPEN_PREFIXES = (
        "/accounts/login/", "/accounts/register/", "/accounts/password-reset/", "/accounts/reset/",
        "/python/", "/node/", "/pypi/", "/npm/", "/api/", "/manage/health/", "/django-admin/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.user.is_authenticated and not request.path.startswith(self.OPEN_PREFIXES):
            static = settings.STATIC_URL if settings.STATIC_URL.startswith("/") else "/" + settings.STATIC_URL
            if not request.path.startswith(static) and SiteSettings.get().login_required:
                return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
        return self.get_response(request)


class SuspendedUserMiddleware:
    """Log out sessions of users that were suspended after they logged in."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and user.is_suspended:
            logout(request)
            messages.error(request, _("Your account has been suspended."))
            return redirect(settings.LOGIN_URL)
        return self.get_response(request)


class SiteLanguageMiddleware:
    """Show the site in the language chosen at Admin -> Settings, for every visitor (no per-user choice)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.utils import translation

        from .models import SiteSettings
        try:
            language = SiteSettings.get().language or settings.LANGUAGE_CODE
        except Exception:   # e.g. before the first migration
            language = settings.LANGUAGE_CODE
        translation.activate(language)
        request.LANGUAGE_CODE = language
        response = self.get_response(request)
        response.headers.setdefault("Content-Language", language)
        translation.deactivate()
        return response
