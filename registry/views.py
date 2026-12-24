from datetime import timedelta
from datetime import timezone as dt_timezone

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.db.models.functions import TruncHour
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.utils.translation import gettext as _

from audit.models import AuditEvent
from core.models import SiteSettings
from audit.utils import log_event
from tokens.auth import Identity, authenticate_request

from .models import (NODE, PYTHON, Dependency, Package, PackageFile, PackageMaintainer, PackageVersion, Repository,
                     normalize_name)
from .permissions import can_manage_package, can_read_repository
from .services import (PublishError, import_npm_tarball, publish_python_file, rename_note, rename_package,
                       serve_package_file)


def visible_repositories(request):
    identity = Identity(user=request.user if request.user.is_authenticated else None)
    return [r for r in Repository.objects.all() if can_read_repository(identity, r)]


def daily_series(qs, days=30):
    """[{'day': date, 'count': n, 'pct': 0-100}] for the last `days` days (in TIME_ZONE).

    Groups by UTC hour in the database and maps hours to local days in Python, so no database-side
    time-zone conversion is needed (MySQL returns NULL for CONVERT_TZ without its tz tables loaded).
    """
    start = timezone.localtime() - timedelta(days=days - 1)
    start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = (qs.filter(created_at__gte=start).order_by()
            .annotate(hour=TruncHour("created_at", tzinfo=dt_timezone.utc))
            .values("hour").annotate(n=Count("id")))
    counts = {}
    for r in rows:
        day = timezone.localtime(r["hour"]).date()
        counts[day] = counts.get(day, 0) + r["n"]
    series = []
    peak = max(counts.values(), default=0) or 1
    for i in range(days):
        day = (start + timedelta(days=i)).date()
        n = counts.get(day, 0)
        series.append({"day": day, "count": n, "pct": round(n * 100 / peak)})
    return series


def package_list(request, ecosystem=None):
    repos = visible_repositories(request)
    qs = Package.objects.filter(repository__in=repos).public().select_related("repository")
    eco = ecosystem or request.GET.get("eco", "")
    if eco in (PYTHON, NODE):
        qs = qs.filter(repository__ecosystem=eco)
    repo_slug = request.GET.get("repo", "")
    if repo_slug:
        qs = qs.filter(repository__slug=repo_slug)
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(summary__icontains=q) | Q(keywords__icontains=q)
                       | Q(author__icontains=q))
    sort = request.GET.get("sort", "updated")
    order = {"name": "normalized_name", "downloads": "-download_count", "updated": "-updated_at",
             "new": "-created_at"}.get(sort, "-updated_at")
    qs = qs.annotate(version_count=Count("versions")).order_by(order)
    page = Paginator(qs, 25).get_page(request.GET.get("page"))
    return render(request, "registry/package_list.html", {
        "page": page, "q": q, "eco": eco, "sort": sort, "repo_slug": repo_slug,
        "repositories": [r for r in repos if not eco or r.ecosystem == eco],
        "fixed_eco": ecosystem,
    })


def _get_package(request, repo, name):
    repository = get_object_or_404(Repository, slug=repo)
    package = Package.lookup(repository, name)
    if package is None:
        raise Http404
    identity = Identity(user=request.user if request.user.is_authenticated else None)
    if not can_read_repository(identity, repository):
        raise Http404
    return package


def _dependency_rows(version):
    if version is None:
        return []
    deps = list(version.dependencies.all())
    repo_ids = Repository.objects.filter(ecosystem=version.package.ecosystem).values_list("id", flat=True)
    local = {p.normalized_name: p for p in Package.objects.filter(
        repository_id__in=repo_ids, normalized_name__in=[d.normalized_name for d in deps]).select_related("repository")}
    return [(d, local.get(d.normalized_name)) for d in deps]


def package_detail(request, repo, name, version=None):
    package = _get_package(request, repo, name)
    show_pending = package.can_see_pending(request.user)
    versions = package.sorted_versions(include_pending=show_pending, uploader=request.user)
    if not versions and not show_pending:
        raise Http404
    if version:
        current = next((v for v in versions if v.version == version), None)
        if current is None:
            raise Http404(_("No such version"))
    else:
        current = package.latest_version() or (versions[0] if versions else None)
    files = list(current.files.all()) if current else []
    dependents = (Package.objects.public().filter(versions__dependencies__normalized_name=package.normalized_name,
                                         repository__ecosystem=package.ecosystem)
                  .exclude(pk=package.pk).distinct()[:30])
    downloads = AuditEvent.objects.filter(package=package, action=AuditEvent.DOWNLOAD)
    series = daily_series(downloads, 30)
    now = timezone.now()
    stats = {
        "total": package.download_count,
        "day": downloads.filter(created_at__gte=now - timedelta(days=1)).count(),
        "week": downloads.filter(created_at__gte=now - timedelta(days=7)).count(),
        "month": sum(s["count"] for s in series),
    }
    topics = package.forum_topics.select_related("author").order_by("-updated_at")[:5]
    return render(request, "registry/package_detail.html", {
        "package": package, "repository": package.repository, "versions": versions, "current": current,
        "files": files, "deps": _dependency_rows(current), "dependents": dependents, "series": series,
        "stats": stats, "maintainers": package.maintainers.select_related("user"),
        "can_manage": can_manage_package(request.user, package), "topics": topics,
        "is_latest": current is not None and current == package.latest_version(),
        "needs_key": SiteSettings.get().api_key_required_for(package.repository),
    })


def web_download(request, file_id):
    pf = get_object_or_404(PackageFile.objects.select_related("version__package__repository"), pk=file_id)
    resp, decision = serve_package_file(request, authenticate_request(request), pf)
    if resp is not None:
        return resp
    messages.error(request, decision.message)
    return redirect(pf.version.package.get_absolute_url())


@login_required
def package_manage(request, repo, name):
    package = _get_package(request, repo, name)
    if not can_manage_package(request.user, package):
        messages.error(request, _("Only package owners can manage this package."))
        return redirect(package.get_absolute_url())
    return render(request, "registry/package_manage.html", {
        "package": package, "versions": package.sorted_versions(include_pending=True),
        "maintainers": package.maintainers.select_related("user"),
    })


@login_required
@require_POST
def package_action(request, repo, name):
    package = _get_package(request, repo, name)
    if not can_manage_package(request.user, package):
        return HttpResponse(status=403)
    action = request.POST.get("action")
    User = get_user_model()
    back = redirect("registry:package_manage", repo=repo, name=package.name)

    if action == "add_maintainer":
        username = request.POST.get("username", "").strip()
        user = User.objects.filter(username__iexact=username).first()
        if user is None:
            messages.error(request, _("User %(user)s not found.") % {"user": username})
            return back
        role = request.POST.get("role", PackageMaintainer.ROLE_MAINTAINER)
        if role not in dict(PackageMaintainer.ROLE_CHOICES):
            role = PackageMaintainer.ROLE_MAINTAINER
        PackageMaintainer.objects.update_or_create(package=package, user=user, defaults={"role": role})
        log_event(AuditEvent.MAINTAINER_CHANGED, request=request, package=package, target_user=user,
                  message=f"Added {user.username} as {role}")
        messages.success(request, (_("%(user)s is now an owner of %(package)s.") if role == "owner"
                                   else _("%(user)s is now a maintainer of %(package)s.")) % {
            "user": user.username, "package": package.name})
    elif action == "remove_maintainer":
        m = get_object_or_404(PackageMaintainer, package=package, pk=request.POST.get("maintainer_id"))
        owners = package.maintainers.filter(role=PackageMaintainer.ROLE_OWNER)
        if m.role == PackageMaintainer.ROLE_OWNER and owners.count() == 1:
            messages.error(request, _("A package must keep at least one owner."))
            return back
        log_event(AuditEvent.MAINTAINER_CHANGED, request=request, package=package, target_user=m.user,
                  message=f"Removed {m.user.username}")
        m.delete()
        messages.success(request, _("Maintainer removed."))
    elif action in ("yank", "unyank"):
        v = get_object_or_404(PackageVersion, package=package, pk=request.POST.get("version_id"))
        v.yanked = action == "yank"
        v.yanked_reason = request.POST.get("reason", "")[:255] if v.yanked else ""
        v.save(update_fields=["yanked", "yanked_reason"])
        log_event(AuditEvent.VERSION_YANKED, request=request, package=package, version=v.version,
                  message=("Yanked" if v.yanked else "Un-yanked") + (f": {v.yanked_reason}" if v.yanked_reason else ""))
        messages.success(request, (_("Version %(version)s yanked.") if v.yanked else _("Version %(version)s restored.")) % {
            "version": v.version})
    elif action == "delete_version":
        v = get_object_or_404(PackageVersion, package=package, pk=request.POST.get("version_id"))
        log_event(AuditEvent.VERSION_DELETED, request=request, package=package, version=v.version)
        for f in v.files.all():
            f.delete()
        v.delete()
        tags = {k: val for k, val in (package.dist_tags or {}).items() if val != v.version}
        package.dist_tags = tags
        package.save(update_fields=["dist_tags", "updated_at"])
        messages.success(request, _("Version %(version)s deleted.") % {"version": v.version})
        if not package.versions.exists():
            messages.info(request, _("The package has no versions left."))
    elif action == "delete_file":
        f = get_object_or_404(PackageFile, version__package=package, pk=request.POST.get("file_id"))
        log_event(AuditEvent.VERSION_DELETED, request=request, package=package, version=f.version.version,
                  filename=f.filename, message="File deleted")
        f.delete()
        messages.success(request, _("%(file)s deleted.") % {"file": f.filename})
    elif action == "set_tag" and package.ecosystem == NODE:
        tag = request.POST.get("tag", "").strip()
        ver = request.POST.get("version", "").strip()
        if tag and package.versions.filter(version=ver).exists():
            package.dist_tags = {**(package.dist_tags or {}), tag: ver}
            package.save(update_fields=["dist_tags"])
            messages.success(request, _("dist-tag %(tag)s → %(version)s") % {"tag": tag, "version": ver})
    elif action == "rename":
        if not request.user.is_staff:
            messages.error(request, _("Only administrators can rename packages."))
            return back
        try:
            rename_package(package, request.POST.get("new_name", ""), request=request)
        except PublishError as exc:
            messages.error(request, exc.message)
            return back
        messages.success(request, _("Renamed %(old)s to %(new)s.") % {"old": package.original_name or _("package"), "new": package.name})
        return redirect("registry:package_manage", repo=repo, name=package.name)
    elif action == "delete_package":
        if request.POST.get("confirm") != package.name:
            messages.error(request, _("Type the package name to confirm deletion."))
            return back
        log_event(AuditEvent.PACKAGE_DELETED, request=request, package=package)
        for f in PackageFile.objects.filter(version__package=package):
            f.delete()
        package.delete()
        messages.success(request, _("Package %(package)s deleted.") % {"package": package.name})
        return redirect("accounts:my_packages")
    return back


def _upload_one(request, repo, identity, f):
    """Publish one uploaded file. Returns a result dict for the page (and its script)."""
    try:
        if repo.is_python:
            pf = publish_python_file(repo, f, f.name, identity, request=request, source="browser")
        else:
            pf = import_npm_tarball(repo, f, identity, request=request, filename=f.name, source="browser")
    except PublishError as exc:
        log_event(AuditEvent.UPLOAD_REJECTED, request=request, success=False, repository=repo,
                  filename=f.name, message=exc.message)
        message = _("Uploaded before: nothing to do.") if exc.duplicate else exc.message
        return {"file": f.name, "ok": False, "duplicate": exc.duplicate, "message": message}
    note = rename_note(pf)
    pending = not pf.version.approved
    if getattr(pf, "review", False):
        status = _("you are not a maintainer of %(package)s, so this version waits for an administrator's "
                   "approval.") % {"package": pf.version.package.name}
    elif pending:
        status = _("waiting for an administrator's approval.")
    else:
        status = ""
    message = _("Uploaded %(file)s") % {"file": pf.filename} + (f" ({note})" if note else "") + \
        (": " + status if status else ".")
    return {"file": f.name, "ok": True, "pending": pending, "message": message,
            "package": f"{pf.version.package.name} {pf.version.version}", "url": pf.version.get_absolute_url()}


@login_required
def upload_page(request):
    """Upload packages from the browser (alternative to twine / npm publish).

    Several files can be chosen. The page's script sends them one per request and shows each result as it
    comes (the request carries X-Upload-Batch and gets JSON back); without the script all files go in one
    request and the results are listed on the page."""
    repos = [r for r in visible_repositories(request) if r.allow_uploads]
    results = []
    if request.method == "POST":
        batched = request.headers.get("X-Upload-Batch") == "1"
        repo = get_object_or_404(Repository, pk=request.POST.get("repository"))
        identity = Identity(user=request.user)
        files = request.FILES.getlist("file")
        if not files:
            if batched:
                return JsonResponse({"results": [], "error": _("Choose a file to upload.")}, status=400)
            messages.error(request, _("Choose at least one file to upload."))
        else:
            results = [_upload_one(request, repo, identity, f) for f in files]
            if batched:
                return JsonResponse({"results": results})
            if len(results) == 1:
                (messages.success if results[0]["ok"] else messages.error)(request, results[0]["message"])
                if results[0]["ok"]:
                    return redirect(results[0]["url"])
                results = []
    return render(request, "registry/upload.html", {
        "repositories": repos, "results": results,
        "uploaded": sum(1 for r in results if r["ok"]),
        "already": sum(1 for r in results if r.get("duplicate")),
        "failed": sum(1 for r in results if not r["ok"] and not r.get("duplicate")),
    })
