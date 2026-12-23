"""Publishing, downloading and traffic monitoring logic shared by pip/npm/web/import code paths."""
import base64
import hashlib
import io
import ipaddress
import logging
from dataclasses import dataclass
from datetime import timedelta

from django.core.files import File
from django.db import IntegrityError, models, transaction
from django.http import FileResponse
from django.utils import timezone
from packaging.version import InvalidVersion, Version

from audit.models import AuditEvent
from audit.utils import log_event
from core.models import BlockedIP, SiteSettings, TrafficAlert

from . import metadata as md
from .models import (NODE, PYTHON, Dependency, Package, PackageFile, PackageMaintainer, PackageVersion,
                     normalize_name)
from .permissions import can_read_repository, publish_denial
from .versioning import is_prerelease, sort_versions

logger = logging.getLogger("hub.registry")


class PublishError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass
class Hashes:
    sha256: str
    sha1: str
    sha512_b64: str
    size: int

    @property
    def integrity(self):
        return f"sha512-{self.sha512_b64}"


def compute_hashes(fileobj):
    fileobj.seek(0)
    h256, h1, h512 = hashlib.sha256(), hashlib.sha1(), hashlib.sha512()
    size = 0
    for chunk in iter(lambda: fileobj.read(1024 * 1024), b""):
        size += len(chunk)
        h256.update(chunk)
        h1.update(chunk)
        h512.update(chunk)
    fileobj.seek(0)
    return Hashes(h256.hexdigest(), h1.hexdigest(), base64.b64encode(h512.digest()).decode(), size)


def _check_limits(repository, size):
    site = SiteSettings.get()
    if size > site.max_upload_mb * 1024 * 1024:
        raise PublishError(f"File exceeds the maximum upload size of {site.max_upload_mb} MB.", 413)
    if repository.quota_mb:
        if repository.storage_used() + size > repository.quota_mb * 1024 * 1024:
            raise PublishError(f"Repository '{repository.slug}' storage quota exceeded.", 507)


def _apply_dependencies(version, deps):
    eco = version.package.ecosystem
    Dependency.objects.bulk_create([
        Dependency(version=version, name=d["name"][:214], normalized_name=normalize_name(eco, d["name"])[:214],
                   specifier=d.get("specifier", "")[:255], kind=d.get("kind", "runtime"),
                   marker=d.get("marker", "")[:255])
        for d in deps
    ])


def _store(repository, identity, request, *, name, version, filename, fileobj, packagetype, python_tag,
           hashes, version_fields, package_fields, deps, source):
    """Create package/version/file rows and persist the file. Returns PackageFile."""
    eco = repository.ecosystem
    normalized = normalize_name(eco, name)
    user = identity.user
    package = Package.objects.filter(repository=repository, normalized_name=normalized).first()

    denial = publish_denial(identity, repository, package)
    if denial:
        raise PublishError(denial, 403)

    if eco == PYTHON and PackageFile.objects.filter(repository=repository, filename=filename).exists():
        raise PublishError("File already exists. See the package page to manage existing files.", 400)
    if package is not None and eco == NODE and package.versions.filter(version=version).exists():
        raise PublishError(f"You cannot publish over the previously published version {version}.", 403)

    _check_limits(repository, hashes.size)

    with transaction.atomic():
        created_package = False
        if package is None:
            package = Package.objects.create(repository=repository, name=name, normalized_name=normalized)
            created_package = True
            if user is not None:
                PackageMaintainer.objects.create(package=package, user=user, role=PackageMaintainer.ROLE_OWNER)

        pv, created_version = PackageVersion.objects.get_or_create(
            package=package, version=version,
            defaults={**version_fields, "uploaded_by": user},
        )
        if created_version:
            _apply_dependencies(pv, deps)

        pf = PackageFile(repository=repository, version=pv, filename=filename, packagetype=packagetype,
                         python_version=python_tag, size=hashes.size, sha256=hashes.sha256, sha1=hashes.sha1,
                         integrity=hashes.integrity, uploaded_by=user)
        fileobj.seek(0)
        pf.file.save(filename, File(fileobj), save=False)
        try:
            pf.save()
        except IntegrityError:
            pf.file.storage.delete(pf.file.name)
            raise PublishError("File already exists.", 400)

        # Refresh package-level fields when this upload is (or becomes) the newest stable release.
        all_versions = [v.version for v in package.versions.all()]
        newest = sort_versions(all_versions, eco, reverse=True)
        stable = [v for v in newest if not is_prerelease(v, eco)]
        if created_package or (stable and stable[0] == version) or (not stable and newest[0] == version):
            for key, value in package_fields.items():
                if value:
                    setattr(package, key, value)
        package.save()

    log_event(AuditEvent.IMPORT if source == "import" else AuditEvent.UPLOAD, request=request, user=user,
              package=package, version=version, filename=filename, via_token=identity.via_token,
              size=hashes.size, sha256=hashes.sha256, ecosystem=eco)
    return pf


# --------------------------------------------------------------------------- Python


def publish_python_file(repository, fileobj, filename, identity, request=None, form=None, source="upload"):
    """Store a wheel or sdist. `form` is the twine upload form (QueryDict) when available."""
    form = form or {}
    filename = filename.replace("\\", "/").split("/")[-1]
    kind = md.python_file_kind(filename)
    if kind is None:
        raise PublishError("Only .whl and .tar.gz files are accepted for Python repositories.")
    try:
        fn_name, fn_version, py_tag = md.parse_python_filename(filename)
    except md.MetadataError as exc:
        raise PublishError(str(exc))

    hashes = compute_hashes(fileobj)
    if hashes.size == 0:
        raise PublishError("Uploaded file is empty.")
    expected = form.get("sha256_digest") if hasattr(form, "get") else None
    if expected and expected.lower() != hashes.sha256:
        raise PublishError("The sha256 digest does not match the uploaded file.")

    try:
        meta = md.read_python_metadata(fileobj, filename) or {}
    except md.MetadataError as exc:
        raise PublishError(str(exc))

    def field(key):
        return meta.get(key) or (form.get(key) if hasattr(form, "get") else "") or ""

    name = field("name") or fn_name
    version = field("version") or fn_version
    if not md.valid_python_name(name):
        raise PublishError(f"Invalid project name: {name!r}")
    if normalize_name(PYTHON, name) != normalize_name(PYTHON, fn_name):
        raise PublishError(f"Filename {filename!r} does not match project name {name!r}.")
    try:
        Version(version)
    except InvalidVersion:
        raise PublishError(f"Invalid PEP 440 version: {version!r}")

    requires = meta.get("requires_dist")
    if requires is None and hasattr(form, "getlist"):
        requires = form.getlist("requires_dist")
    deps = md.parse_requires_dist(requires or [])
    home = field("home_page")
    project_urls = meta.get("project_urls") or []
    repo_url = ""
    for entry in project_urls:
        label, _, url = entry.partition(",")
        url = url.strip()
        if not home and label.strip().lower() in ("homepage", "home", "documentation"):
            home = url
        if label.strip().lower() in ("source", "repository", "source code", "code"):
            repo_url = url
    stored_meta = {k: v for k, v in meta.items() if k != "description"}

    return _store(
        repository, identity, request,
        name=name, version=version, filename=filename, fileobj=fileobj, packagetype=kind,
        python_tag=py_tag if kind == "bdist_wheel" else "source", hashes=hashes,
        version_fields={"summary": field("summary")[:512], "requires_python": field("requires_python")[:100],
                        "metadata": stored_meta},
        package_fields={"summary": field("summary")[:512], "description": field("description"),
                        "description_content_type": field("description_content_type")[:80],
                        "homepage": home[:500] if home.startswith(("http://", "https://")) else "",
                        "repository_url": repo_url[:500], "license": field("license")[:200],
                        "author": field("author")[:200], "keywords": field("keywords")[:500]},
        deps=deps, source=source,
    )


# --------------------------------------------------------------------------- npm


def _npm_fields(manifest):
    repo = manifest.get("repository")
    if isinstance(repo, dict):
        repo = repo.get("url", "")
    author = manifest.get("author") or ""
    if isinstance(author, dict):
        author = author.get("name", "")
    homepage = manifest.get("homepage") or ""
    keywords = manifest.get("keywords") or []
    lic = manifest.get("license") or ""
    if isinstance(lic, dict):
        lic = lic.get("type", "")
    return {
        "summary": str(manifest.get("description") or "")[:512],
        "description": str(manifest.get("readme") or ""),
        "description_content_type": "text/markdown",
        "homepage": homepage[:500] if isinstance(homepage, str) and homepage.startswith(("http://", "https://")) else "",
        "repository_url": str(repo or "")[:500],
        "license": str(lic)[:200],
        "author": str(author)[:200],
        "keywords": ", ".join(map(str, keywords))[:500] if isinstance(keywords, list) else str(keywords)[:500],
    }


def _clean_manifest(manifest):
    drop = {"readme", "_id", "_rev", "dist", "_attachments", "_resolved", "_integrity", "_from", "gitHead"}
    return {k: v for k, v in manifest.items() if k not in drop}


def store_npm_version(repository, manifest, tarball_bytes, identity, request=None, source="upload",
                      expected_shasum=None, expected_integrity=None):
    name = manifest.get("name", "")
    version = str(manifest.get("version", ""))
    if not md.valid_npm_name(name):
        raise PublishError(f"Invalid npm package name: {name!r}")
    if not version or not md._SEMVER_OK(version):
        raise PublishError(f"Invalid semver version: {version!r}")
    fileobj = io.BytesIO(tarball_bytes)
    hashes = compute_hashes(fileobj)
    if hashes.size == 0:
        raise PublishError("Tarball is empty.")
    if expected_shasum and expected_shasum != hashes.sha1:
        raise PublishError("Tarball shasum does not match the manifest.")
    if expected_integrity and expected_integrity.startswith("sha512-") and expected_integrity != hashes.integrity:
        raise PublishError("Tarball integrity does not match the manifest.")
    fields = _npm_fields(manifest)
    pf = _store(
        repository, identity, request,
        name=name, version=version, filename=md.npm_tarball_filename(name, version), fileobj=fileobj,
        packagetype=PackageFile.TYPE_NPM, python_tag="", hashes=hashes,
        version_fields={"summary": fields["summary"], "metadata": _clean_manifest(manifest)},
        package_fields=fields, deps=md.npm_dependencies(manifest), source=source,
    )
    return pf


def publish_npm(repository, url_name, body, identity, request=None):
    """Handle the JSON document `npm publish` PUTs to /<name>."""
    name = body.get("name") or url_name
    if name != url_name:
        raise PublishError("Package name in the document does not match the URL.")
    attachments = body.get("_attachments") or {}
    versions = body.get("versions") or {}
    if not attachments or not versions:
        raise PublishError("Only 'npm publish' is supported here. Use the web UI to deprecate, "
                           "unpublish or change dist-tags.", 400)
    published = []
    for version, manifest in versions.items():
        manifest = dict(manifest)
        manifest.setdefault("name", name)
        manifest.setdefault("version", version)
        key = f"{name}-{version}.tgz"
        att = attachments.get(key) or (next(iter(attachments.values())) if len(attachments) == 1 else None)
        if not att or "data" not in att:
            raise PublishError(f"Missing tarball attachment for version {version}.")
        try:
            data = base64.b64decode(att["data"])
        except Exception:
            raise PublishError("Tarball attachment is not valid base64.")
        dist = manifest.get("dist") or {}
        pf = store_npm_version(repository, manifest, data, identity, request,
                               expected_shasum=dist.get("shasum"), expected_integrity=dist.get("integrity"))
        published.append(pf)

    package = published[0].version.package
    tags = dict(package.dist_tags or {})
    for tag, ver in (body.get("dist-tags") or {}).items():
        if package.versions.filter(version=ver).exists():
            tags[tag] = ver
    if "latest" not in tags:
        tags["latest"] = published[-1].version.version
    package.dist_tags = tags
    package.save(update_fields=["dist_tags", "updated_at"])
    return published


def import_npm_tarball(repository, fileobj, identity, request=None):
    manifest = md.read_npm_tarball(fileobj)
    fileobj.seek(0)
    pf = store_npm_version(repository, manifest, fileobj.read(), identity, request, source="import")
    package = pf.version.package
    tags = dict(package.dist_tags or {})
    from .versioning import latest
    best = latest([v.version for v in package.versions.all()], NODE)
    tags["latest"] = best
    package.dist_tags = tags
    package.save(update_fields=["dist_tags"])
    return pf


# --------------------------------------------------------------------------- downloads


@dataclass
class Decision:
    allowed: bool
    status: int = 200
    message: str = ""


def check_read(identity, repository):
    if identity.error:
        return Decision(False, 401, identity.error)
    if not can_read_repository(identity, repository):
        if identity.user is None:
            return Decision(False, 401, "Authentication required for this repository.")
        return Decision(False, 403, "You do not have access to this repository.")
    return Decision(True)


def check_download(request, identity, package=None, repository=None):
    """Download policy. `package` is None for packages proxied from an upstream registry."""
    repository = repository or package.repository
    site = SiteSettings.get()
    if site.global_download_block:
        return Decision(False, 403, site.download_block_message)
    if BlockedIP.match(getattr(request, "client_ip", None), downloads=True):
        return Decision(False, 403, "Downloads from your IP address have been blocked.")
    if identity.error:
        return Decision(False, 401, identity.error)
    if identity.user is None and not site.anonymous_downloads:
        return Decision(False, 401, "Authentication is required to download packages.")
    if identity.user is not None and identity.user.download_blocked:
        return Decision(False, 403, "Downloads have been disabled for your account.")
    decision = check_read(identity, repository)
    if not decision.allowed:
        return decision
    if not repository.allow_downloads:
        return Decision(False, 403, f"Downloads from repository '{repository.slug}' are disabled.")
    if package is not None and package.download_blocked:
        return Decision(False, 403, f"Downloads of '{package.name}' are blocked"
                                    + (f": {package.blocked_reason}" if package.blocked_reason else "."))
    return Decision(True)


def serve_package_file(request, identity, pf):
    """Run access checks, record the download and stream the file. Returns (response|None, Decision)."""
    package = pf.version.package
    decision = check_download(request, identity, package)
    if not decision.allowed:
        log_event(AuditEvent.DOWNLOAD_DENIED, request=request, user=identity.user, success=False,
                  package=package, version=pf.version.version, filename=pf.filename,
                  via_token=identity.via_token, message=decision.message)
        return None, decision
    try:
        handle = pf.file.open("rb")
    except FileNotFoundError:
        return None, Decision(False, 404, "File is missing from storage.")

    PackageFile.objects.filter(pk=pf.pk).update(download_count=models.F("download_count") + 1)
    PackageVersion.objects.filter(pk=pf.version_id).update(download_count=models.F("download_count") + 1)
    Package.objects.filter(pk=package.pk).update(download_count=models.F("download_count") + 1)
    log_event(AuditEvent.DOWNLOAD, request=request, user=identity.user, package=package,
              version=pf.version.version, filename=pf.filename, via_token=identity.via_token)
    check_traffic(getattr(request, "client_ip", None), identity.user)

    content_type = "application/octet-stream"
    if pf.filename.endswith((".tgz", ".tar.gz")):
        content_type = "application/gzip"
    elif pf.filename.endswith(".whl"):
        content_type = "application/zip"
    resp = FileResponse(handle, as_attachment=True, filename=pf.filename, content_type=content_type)
    resp["X-Checksum-Sha256"] = pf.sha256
    return resp, decision


def serve_proxied_tarball(request, identity, repository, name, version, filename, upstream_url):
    """Stream an upstream npm tarball through the hub with the same checks/audit as hosted files."""
    from django.http import StreamingHttpResponse

    from .upstream import UpstreamError, open_tarball

    decision = check_download(request, identity, repository=repository)
    common = dict(request=request, user=identity.user, repository=repository, package_name=name,
                  version=version, filename=filename, via_token=identity.via_token, proxied=True)
    if not decision.allowed:
        log_event(AuditEvent.DOWNLOAD_DENIED, success=False, message=decision.message, **common)
        return None, decision
    try:
        upstream = open_tarball(upstream_url)
    except UpstreamError as exc:
        return None, Decision(False, 502, str(exc))
    log_event(AuditEvent.DOWNLOAD, message="proxied from upstream", **common)
    check_traffic(getattr(request, "client_ip", None), identity.user)

    def chunks():
        try:
            for chunk in iter(lambda: upstream.read(64 * 1024), b""):
                yield chunk
        finally:
            upstream.close()

    resp = StreamingHttpResponse(chunks(), content_type="application/octet-stream")
    length = upstream.headers.get("Content-Length")
    if length:
        resp["Content-Length"] = length
    return resp, decision


# --------------------------------------------------------------------------- monitoring


def check_traffic(ip, user=None):
    """Flag (and optionally block) IPs that download suspiciously many packages."""
    if not ip:
        return None
    try:
        site = SiteSettings.get()
        now = timezone.now()
        since = now - timedelta(minutes=site.monitor_window_minutes)
        qs = AuditEvent.objects.filter(action=AuditEvent.DOWNLOAD, ip=ip, created_at__gte=since)
        count = qs.count()
        kind = threshold = value = None
        if count >= site.max_downloads_per_window:
            kind, threshold, value = TrafficAlert.KIND_RATE, site.max_downloads_per_window, count
        elif count >= site.max_distinct_packages_per_window:
            distinct = qs.order_by().values("package_name").distinct().count()
            if distinct >= site.max_distinct_packages_per_window:
                kind, threshold, value = TrafficAlert.KIND_DISTINCT, site.max_distinct_packages_per_window, distinct
        if kind is None:
            return None
        if TrafficAlert.objects.filter(ip=ip, created_at__gte=since).exists():
            return None

        auto = site.auto_block and not BlockedIP.match(ip, downloads=True)
        alert = TrafficAlert.objects.create(
            ip=ip, user=user if user is not None and user.pk else None, kind=kind, count=value,
            threshold=threshold, window_minutes=site.monitor_window_minutes, auto_blocked=auto,
        )
        log_event(AuditEvent.TRAFFIC_ALERT, user=user, ip=ip, success=False,
                  message=f"{alert.get_kind_display()}: {value} in {site.monitor_window_minutes} min "
                          f"(threshold {threshold})")
        if auto:
            BlockedIP.objects.create(
                network=str(ipaddress.ip_network(ip)), scope=BlockedIP.SCOPE_DOWNLOADS, automatic=True,
                reason=f"Auto-blocked: {alert.get_kind_display()} ({value} in {site.monitor_window_minutes} min)",
                expires_at=now + timedelta(hours=site.auto_block_hours),
            )
            log_event(AuditEvent.IP_AUTO_BLOCKED, ip=ip, user=None, actor_name="system",
                      message=f"Blocked for {site.auto_block_hours}h")
        return alert
    except Exception:  # monitoring must never break downloads
        logger.exception("Traffic check failed")
        return None
