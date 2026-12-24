from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.models import User

from core.markdown import render_markdown
from core.models import FAQ, SiteSettings
from forum.models import Topic
from registry.models import NODE, PYTHON, Package, PackageVersion, Repository
from registry.permissions import can_read_repository
from registry.views import visible_repositories
from tokens.auth import authenticate_request


def top_contributors(repos, limit=8):
    """Users who published the most approved versions in the repositories the visitor can see."""
    published = Q(packageversion__approved=True, packageversion__package__repository__in=repos)
    return list(
        User.objects.filter(is_active=True, is_suspended=False)
        .annotate(uploads=Count("packageversion", filter=published),
                  packages=Count("packageversion__package", filter=published, distinct=True))
        .filter(uploads__gt=0)
        .order_by("-uploads", "-packages", "username")[:limit]
    )


def package_growth(pkgs, max_points=180):
    """Cumulative number of packages per ecosystem over time, for the home page chart.

    Dates are bucketed in Python (not in SQL) so MySQL needs no time-zone tables. Daily points while the
    history is short; weekly or monthly once it is long, so the chart stays readable.
    """
    rows = sorted((timezone.localtime(created).date(), eco)
                  for created, eco in pkgs.values_list("created_at", "repository__ecosystem"))
    if not rows:
        return None
    start = rows[0][0] - timedelta(days=1)   # begin at zero, the day before the first package
    end = max(timezone.localdate(), rows[-1][0])
    span = (end - start).days
    step = 1 if span <= max_points else 7 if span <= max_points * 7 else 30
    points, totals, i = [], {PYTHON: 0, NODE: 0}, 0
    day = start
    while True:
        while i < len(rows) and rows[i][0] <= day:
            totals[rows[i][1]] = totals.get(rows[i][1], 0) + 1
            i += 1
        points.append({"date": day.isoformat(), "python": totals[PYTHON], "node": totals[NODE]})
        if day >= end:
            break
        day = min(day + timedelta(days=step), end)
    return {"step": {1: "day", 7: "week", 30: "month"}[step], "points": points}


def home(request):
    repos = visible_repositories(request)
    pkgs = Package.objects.filter(repository__in=repos).public().select_related("repository")
    return render(request, "core/home.html", {
        "contributors": top_contributors(repos),
        "growth": package_growth(pkgs),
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


def client_setup(base, python_repos, node_repos):
    """Values for the "Set up your computer" commands, built from the hub's public address."""
    scheme, rest = base.split("://", 1)
    host = urlsplit(base).hostname or ""
    setup = {"host": host, "trusted_host": host if scheme == "http" else ""}
    if python_repos:
        r = python_repos[0]
        setup.update(py_repo=r.slug, py_needs_key=r.needs_key,
                     py_url=f"{base}/python/{r.slug}/simple/",
                     py_key_url=f"{scheme}://__token__:<API_KEY>@{rest}/python/{r.slug}/simple/")
    if node_repos:
        r = node_repos[0]
        setup.update(node_repo=r.slug, node_needs_key=r.needs_key,
                     node_url=f"{base}/node/{r.slug}/",
                     node_auth=f"//{rest}/node/{r.slug}/:_authToken")
    return setup


def docs(request):
    site = SiteSettings.get()
    repos = visible_repositories(request)
    for r in repos:
        r.needs_key = site.api_key_required_for(r)
    base = base_url(request)
    python_repos = [r for r in repos if r.ecosystem == PYTHON]
    node_repos = [r for r in repos if r.ecosystem == NODE]
    return render(request, "core/docs.html", {
        "key_required": site.api_key_required,
        "some_need_key": any(r.needs_key for r in repos),
        "base": base,
        "python_repos": python_repos,
        "node_repos": node_repos,
        "setup": client_setup(base, python_repos, node_repos),
        "host": request.get_host(),
        "hostname": request.get_host().rsplit(":", 1)[0] if not request.get_host().endswith("]") else request.get_host(),
    })


def api_whoami(request):
    """Used by the hub-import tool to validate its token."""
    identity = authenticate_request(request)
    if identity.user is None:
        return JsonResponse({"error": identity.error or _("Not authenticated")}, status=401)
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
        return JsonResponse({"error": _("Authentication is required: use an API key.")}, status=401)
    base = base_url(request)
    data = []
    for r in Repository.objects.all():
        if not can_read_repository(identity, r):
            continue
        data.append({
            "slug": r.slug, "name": r.name, "ecosystem": r.ecosystem, "private": r.is_private,
            "allow_uploads": r.allow_uploads, "url": base + r.registry_path(),
            "upload_url": base + (f"/python/{r.slug}/legacy/" if r.is_python else f"/node/{r.slug}/"),
        })
    return JsonResponse({"repositories": data})


def error_403(request, exception=None):
    return render(request, "core/error.html", {"code": 403, "message": _("You don't have access to this page.")},
                  status=403)


def error_404(request, exception=None):
    return render(request, "core/error.html", {"code": 404, "message": _("Page not found.")}, status=404)


def translated_default(text):
    """The translation of a default FAQ text (core.faq_defaults); any other text unchanged."""
    return _(text) if text else text


def faq_sections(entries):
    """Group FAQ entries by section, in the sections' fixed order."""
    groups = {}
    for e in entries:
        groups.setdefault(e.section, []).append(e)
    labels = dict(FAQ.SECTIONS)
    return [{"key": k, "label": labels.get(k, k), "entries": groups[k]}
            for k in sorted(groups, key=FAQ.section_rank)]


def faq(request):
    base = base_url(request)
    entries = list(FAQ.objects.filter(is_published=True))
    for e in entries:
        # default questions are translated (manage.py makepo collects them); edited ones are shown as written
        e.question = translated_default(e.question)
        e.answer_html = render_markdown(translated_default(e.answer.replace("\r\n", "\n")).replace("{HUB}", base))
    return render(request, "core/faq.html", {"sections": faq_sections(entries)})
