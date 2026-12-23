"""npm registry API (subset): packuments, tarballs, publish, login, whoami, search."""
import json
from datetime import timezone as dt_timezone

from django.conf import settings
from django.contrib.auth import authenticate
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from audit.models import AuditEvent
from audit.utils import log_event
from tokens.auth import authenticate_request
from tokens.models import APIToken

from .models import NODE, Package, PackageFile, Repository, normalize_name
from . import upstream
from .services import PublishError, check_read, publish_npm, serve_package_file, serve_proxied_tarball
from .versioning import latest, sort_versions


def _repo(slug):
    return get_object_or_404(Repository, slug=slug, ecosystem=NODE)


def _error(message, status):
    resp = JsonResponse({"error": message}, status=status)
    if status == 401:
        resp["WWW-Authenticate"] = 'Bearer realm="Python & Node Hub"'
    return resp


def _base_url(request):
    return settings.PUBLIC_BASE_URL or request.build_absolute_uri("/").rstrip("/")


def _iso(dt):
    return dt.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z") if dt else None


def _get_package(repository, name):
    return Package.objects.filter(repository=repository, normalized_name=normalize_name(NODE, name)).first()


def upstream_packument(request, repository, name):
    """Rewritten upstream document for a name not hosted here, or None. Raises UpstreamError."""
    doc = upstream.fetch_packument(repository, name)
    if doc is None:
        return None
    base = _base_url(request)
    return upstream.rewrite_packument(
        doc, lambda fn: base + reverse("npm:tarball", args=[repository.slug, name, fn]))


def build_packument(request, repository, package):
    base = _base_url(request)
    versions, times = {}, {"created": _iso(package.created_at), "modified": _iso(package.updated_at)}
    pkg_versions = list(package.versions.prefetch_related("files"))
    for v in sort_versions(pkg_versions, NODE):
        f = next((x for x in v.files.all() if x.packagetype == PackageFile.TYPE_NPM), None)
        if f is None:
            continue
        manifest = dict(v.metadata or {})
        manifest.update({"name": package.name, "version": v.version, "_id": f"{package.name}@{v.version}"})
        manifest["dist"] = {
            "tarball": base + reverse("npm:tarball", args=[repository.slug, package.name, f.filename]),
            "shasum": f.sha1,
            "integrity": f.integrity,
        }
        if v.yanked:
            manifest["deprecated"] = v.yanked_reason or "This version has been deprecated."
        versions[v.version] = manifest
        times[v.version] = _iso(v.created_at)
    tags = {k: val for k, val in (package.dist_tags or {}).items() if val in versions}
    if "latest" not in tags and versions:
        tags["latest"] = latest(list(versions.keys()), NODE)
    return {
        "_id": package.name,
        "name": package.name,
        "description": package.summary,
        "dist-tags": tags,
        "versions": versions,
        "time": times,
        "readme": package.description,
        "license": package.license,
        "homepage": package.homepage,
        "keywords": [k.strip() for k in package.keywords.split(",") if k.strip()],
        "maintainers": [{"name": m.user.username} for m in package.maintainers.select_related("user")],
    }


def root(request, repo):
    repository = _repo(repo)
    return JsonResponse({
        "db_name": repository.slug,
        "doc_count": repository.packages.count(),
        "registry": "Python & Node Hub",
    })


def ping(request, repo):
    _repo(repo)
    return JsonResponse({})


def whoami(request, repo):
    _repo(repo)
    identity = authenticate_request(request, allow_session=False)
    if identity.user is None:
        return _error(identity.error or "You must be logged in.", 401)
    return JsonResponse({"username": identity.user.username})


@csrf_exempt
def login(request, repo, username):
    """Legacy `npm login` / `npm adduser`: exchange username+password for an API token."""
    repository = _repo(repo)
    if request.method != "PUT":
        return _error("Method not allowed", 405)
    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return _error("Invalid JSON body", 400)
    name = body.get("name") or username
    user = authenticate(request, username=name, password=body.get("password", ""))
    if user is None:
        return _error("Invalid username or password. Accounts are created on the website.", 401)
    if user.is_suspended:
        return _error("Your account has been suspended.", 401)
    token, raw = APIToken.issue(user, f"npm login {timezone.now():%Y-%m-%d %H:%M}", scope=APIToken.SCOPE_PUBLISH,
                                expires_days=365, repository=None)
    log_event(AuditEvent.TOKEN_CREATED, request=request, user=user, repository=repository,
              message=f"Token {token.prefix}… created by npm login")
    return JsonResponse({"ok": True, "id": f"org.couchdb.user:{user.username}", "token": raw}, status=201)


def search(request, repo):
    repository = _repo(repo)
    decision = check_read(authenticate_request(request), repository)
    if not decision.allowed:
        return _error(decision.message, decision.status)
    text = request.GET.get("text", "").strip()
    try:
        size = max(1, min(int(request.GET.get("size", 20)), 250))
        offset = max(0, int(request.GET.get("from", 0)))
    except ValueError:
        size, offset = 20, 0
    qs = Package.objects.filter(repository=repository)
    for term in text.split():
        qs = qs.filter(Q(name__icontains=term) | Q(summary__icontains=term) | Q(keywords__icontains=term))
    total = qs.count()
    objects = []
    for p in qs.order_by("-download_count")[offset:offset + size]:
        lv = p.latest_version()
        maintainers = [{"username": m.user.username, "email": ""} for m in p.maintainers.select_related("user")]
        objects.append({
            "package": {
                "name": p.name, "version": lv.version if lv else "", "description": p.summary,
                "maintainers": maintainers,
                "publisher": maintainers[0] if maintainers else {"username": "", "email": ""},
                "keywords": [k.strip() for k in p.keywords.split(",") if k.strip()],
                "date": _iso(p.updated_at),
                "links": {"npm": request.build_absolute_uri(p.get_absolute_url())},
            },
            "score": {"final": 1.0, "detail": {"quality": 1.0, "popularity": 1.0, "maintenance": 1.0}},
            "searchScore": 1.0,
        })
    return JsonResponse({"objects": objects, "total": total, "time": _iso(timezone.now())})


@csrf_exempt
def audit_stub(request, repo):
    """npm install calls the advisory endpoints; answer 'no advisories' instead of 404."""
    return JsonResponse({})


@csrf_exempt
def package_document(request, repo, name):
    repository = _repo(repo)
    if request.method in ("GET", "HEAD"):
        decision = check_read(authenticate_request(request), repository)
        if not decision.allowed:
            return _error(decision.message, decision.status)
        package = _get_package(repository, name)
        if package is None:
            try:
                doc = upstream_packument(request, repository, name)
            except upstream.UpstreamError as exc:
                return _error(f"Not hosted here and {exc}", 502)
            return JsonResponse(doc) if doc else _error("Not found", 404)
        return JsonResponse(build_packument(request, repository, package))

    if request.method == "PUT":
        identity = authenticate_request(request, allow_session=False)
        if identity.error or identity.user is None:
            return _error(identity.error or "You must be logged in to publish packages.", 401)
        length = int(request.META.get("CONTENT_LENGTH") or 0)
        if length > settings.NPM_MAX_PUBLISH_BYTES:
            return _error("Publish payload too large.", 413)
        try:
            body = json.loads(request.read() or b"{}")
        except ValueError:
            return _error("Invalid JSON body", 400)
        try:
            published = publish_npm(repository, name, body, identity, request)
        except PublishError as exc:
            log_event(AuditEvent.UPLOAD_REJECTED, request=request, user=identity.user, success=False,
                      repository=repository, package_name=name, via_token=identity.via_token,
                      version=",".join((body.get("versions") or {}).keys())[:128], message=exc.message)
            return _error(exc.message, exc.status)
        return JsonResponse({"ok": True, "id": name,
                             "versions": [pf.version.version for pf in published]}, status=201)

    return _error("Unsupported operation. Use the web UI to unpublish or deprecate versions.", 405)


@csrf_exempt
def package_revision(request, repo, name, rev):
    return _error("Unpublish/deprecate via the npm CLI is not supported. Use the web UI.", 405)


def version_document(request, repo, name, version):
    repository = _repo(repo)
    decision = check_read(authenticate_request(request), repository)
    if not decision.allowed:
        return _error(decision.message, decision.status)
    package = _get_package(repository, name)
    if package is not None:
        doc = build_packument(request, repository, package)
    else:
        try:
            doc = upstream_packument(request, repository, name)
        except upstream.UpstreamError as exc:
            return _error(str(exc), 502)
        if not doc:
            return _error("Not found", 404)
    version = (doc.get("dist-tags") or {}).get(version, version)
    if version not in (doc.get("versions") or {}):
        return _error("Version not found", 404)
    return JsonResponse(doc["versions"][version])


def tarball(request, repo, name, filename):
    repository = _repo(repo)
    package = _get_package(repository, name)
    identity = authenticate_request(request)
    if package is None:
        # Locally hosted names never fall through to upstream (dependency-confusion protection).
        try:
            doc = upstream.fetch_packument(repository, name)
        except upstream.UpstreamError as exc:
            return _error(str(exc), 502)
        version, url = upstream.find_tarball(doc or {}, filename)
        if url is None:
            return _error("Tarball not found", 404)
        resp, decision = serve_proxied_tarball(request, identity, repository, name, version, filename, url)
        return resp if resp is not None else _error(decision.message, decision.status)
    pf = (PackageFile.objects.select_related("version__package__repository")
          .filter(version__package=package, filename=filename).first())
    if pf is None:
        return _error("Tarball not found", 404)
    resp, decision = serve_package_file(request, identity, pf)
    return resp if resp is not None else _error(decision.message, decision.status)
