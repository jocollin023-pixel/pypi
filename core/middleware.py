from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect

from .models import BlockedIP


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
            if request.path.startswith("/npm/"):
                return JsonResponse({"error": "Your IP address has been blocked."}, status=403)
            return HttpResponse(
                "403 Forbidden: your IP address has been blocked by the administrators.",
                status=403,
                content_type="text/plain",
            )
        return self.get_response(request)


class SuspendedUserMiddleware:
    """Log out sessions of users that were suspended after they logged in."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and user.is_suspended:
            logout(request)
            messages.error(request, "Your account has been suspended.")
            return redirect(settings.LOGIN_URL)
        return self.get_response(request)
