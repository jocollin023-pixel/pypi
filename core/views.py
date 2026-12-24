from django.conf import settings
from django.db.models import Sum
from django.http import JsonResponse
from django.shortcuts import render

from core.models import SiteSettings
from forum.models import Topic
from registry.models import NODE, PYTHON, Package, PackageVersion, Repository
from registry.permissions import can_read_repository
from registry.views import visible_repositories
from tokens.auth import authenticate_request


def home(request):
    repos = visible_repositories(request)
    pkgs = Package.objects.filter(repository__in=repos).public().select_related("repository")
    return render(request, "core/home.html", {
        "stats": {
            "python": pkgs.filter(repository__ecosystem=PYTHON).count(),
            "node": pkgs.filter(repository__ecosystem=NODE).count(),
            "versions": PackageVersion.objects.filter(package__repository__in=repos, approved=True).count(),
            "downloads": pkgs.aggregate(s=Sum("download_count"))["s"] or 0,
        },
        "recent": PackageVersion.objects.filter(package__repository__in=repos, approved=True)
                  .select_related("package__repository").order_by("-created_at")[:8],
        "popular": pkgs.order_by("-download_count")[:8],
        "topics": Topic.objects.select_related("category", "author").order_by("-updated_at")[:5],
    })


def base_url(request):
    return settings.PUBLIC_BASE_URL or request.build_absolute_uri("/").rstrip("/")


def docs(request):
    site = SiteSettings.get()
    repos = visible_repositories(request)
    for r in repos:
        r.needs_key = site.api_key_required_for(r)
    return render(request, "core/docs.html", {
        "key_required": site.api_key_required,
        "some_need_key": any(r.needs_key for r in repos),
        "base": base_url(request),
        "python_repos": [r for r in repos if r.ecosystem == PYTHON],
        "node_repos": [r for r in repos if r.ecosystem == NODE],
        "host": request.get_host(),
        "hostname": request.get_host().rsplit(":", 1)[0] if not request.get_host().endswith("]") else request.get_host(),
    })


def api_whoami(request):
    """Used by the hub-import tool to validate its token."""
    identity = authenticate_request(request)
    if identity.user is None:
        return JsonResponse({"error": identity.error or "Not authenticated"}, status=401)
    token = identity.token
    return JsonResponse({
        "username": identity.user.username,
        "is_staff": identity.user.is_staff,
        "token": None if token is None else {
            "name": token.name, "scope": token.scope,
            "repository": token.repository.slug if token.repository else None,
            "expires_at": token.expires_at.isoformat() if token.expires_at else None,
        },
    })


def api_repositories(request):
    identity = authenticate_request(request)
    if identity.error:
        return JsonResponse({"error": identity.error}, status=401)
    if identity.user is None and SiteSettings.get().login_required:
        return JsonResponse({"error": "Authentication is required: use an API token."}, status=401)
    base = base_url(request)
    data = []
    for r in Repository.objects.all():
        if not can_read_repository(identity, r):
            continue
        data.append({
            "slug": r.slug, "name": r.name, "ecosystem": r.ecosystem, "private": r.is_private,
            "allow_uploads": r.allow_uploads, "url": base + r.registry_path(),
            "upload_url": base + (f"/pypi/{r.slug}/legacy/" if r.is_python else f"/npm/{r.slug}/"),
        })
    return JsonResponse({"repositories": data})


def error_403(request, exception=None):
    return render(request, "core/error.html", {"code": 403, "message": "You don't have access to this page."},
                  status=403)


def error_404(request, exception=None):
    return render(request, "core/error.html", {"code": 404, "message": "Page not found."}, status=404)
