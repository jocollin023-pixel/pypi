"""Publishing, downloading and traffic monitoring logic shared by pip/npm/web/import code paths."""
import base64
import hashlib
import io
import ipaddress
import logging
import os
from dataclasses import dataclass
from datetime import timedelta

from django.core.files import File
from django.db import IntegrityError, models, transaction
from django.http import FileResponse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from packaging.version import InvalidVersion, Version

from audit.models import AuditEvent
from audit.utils import log_event
from core.models import BlockedIP, SiteSettings, TrafficAlert

from . import clients
from . import filetypes as ft
from . import metadata as md
from .models import (NODE, PYTHON, Dependency, Package, PackageFile, PackageMaintainer, PackageVersion,
                     normalize_name)
from .permissions import account_denial, can_read_repository, publish_denial
from .versioning import is_prerelease, sort_versions

logger = logging.getLogger("hub.registry")


class PublishError(Exception):
    def __init__(self, message, status=400, duplicate=False):
        super().__init__(message)
        self.message = message
        self.status = status
        self.duplicate = duplicate   # the file or version is already in the repository


def _refuse_duplicate(repository, package, filename, version):
    if repository.is_python and PackageFile.objects.filter(repository=repository, filename=filename).exists():
        raise PublishError(_("File already exists. See the package page to manage existing files."), 400,
                           duplicate=True)
    if package is not None and not repository.is_python and package.versions.filter(version=version).exists():
        raise PublishError(_("You cannot publish over the previously published version %(version)s.") % {"version": version}, 403,
                           duplicate=True)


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
        raise PublishError(_("File exceeds the maximum upload size of %(mb)s MB.") % {"mb": site.max_upload_mb}, 413)
    if repository.quota_mb:
        if repository.storage_used() + size > repository.quota_mb * 1024 * 1024:
            raise PublishError(_("Repository '%(repo)s' storage quota exceeded.") % {"repo": repository.slug}, 507)


def _apply_dependencies(version, deps):
    eco = version.package.ecosystem
    Dependency.objects.bulk_create([
        Dependency(version=version, name=d["name"][:214], normalized_name=normalize_name(eco, d["name"])[:214],
                   specifier=d.get("specifier", "")[:255], kind=d.get("kind", "runtime"),
                   marker=d.get("marker", "")[:255])
        for d in deps
    ])


def _store(repository, identity, request, *, name, version, filename, fileobj, packagetype, python_tag,
           hashes, version_fields, package_fields, deps, source, renamed_from=""):
    """Create package/version/file rows and persist the file. Returns PackageFile."""
    eco = repository.ecosystem
    normalized = normalize_name(eco, name)
    user = identity.user
    package = Package.objects.filter(repository=repository, normalized_name=normalized).first()

    # Account and repository rights first. Then duplicates, before the package's maintainer check, so a file or
    # version that is already here is reported as such (e.g. when uploading a whole node_modules folder).
    denial = account_denial(identity, repository)
    if denial:
        raise PublishError(denial, 403)
    readable = can_read_repository(identity, repository)   # a private repository's contents stay private
    if readable:
        _refuse_duplicate(repository, package, filename, version)

    denial = publish_denial(identity, repository, package)
    review = False
    if denial and source == "browser" and package is not None and readable \
            and publish_denial(identity, repository, None) is None:
        # A new version of someone else's package uploaded from the browser (e.g. from an installed node_modules
        # folder): kept for an administrator to approve or reject (Admin -> Approvals) instead of refused. Only
        # whole new versions: files are never added to a version that exists.
        if package.versions.filter(version=version).exists():
            raise PublishError(denial, 403)
        review = True
    elif denial:
        raise PublishError(denial, 403)
    if not readable:
        _refuse_duplicate(repository, package, filename, version)

    _check_limits(repository, hashes.size)
    pending = review or needs_approval(user, package, source)

    with transaction.atomic():
        created_package = False
        if package is None:
            package = Package.objects.create(repository=repository, name=name, normalized_name=normalized,
                                             original_name=renamed_from[:255])
            created_package = True
            if user is not None:
                PackageMaintainer.objects.create(package=package, user=user, role=PackageMaintainer.ROLE_OWNER)

        pv, created_version = PackageVersion.objects.get_or_create(
            package=package, version=version,
            defaults={**version_fields, "uploaded_by": user, "approved": not pending},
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
            raise PublishError(_("File already exists."), 400, duplicate=True)

        # Refresh package-level fields when this upload is (or becomes) the newest stable release.
        all_versions = [v.version for v in package.versions.all()]
        newest = sort_versions(all_versions, eco, reverse=True)
        stable = [v for v in newest if not is_prerelease(v, eco)]
        is_newest = (stable and stable[0] == version) or (not stable and newest[0] == version)
        if created_package or (is_newest and pv.approved):  # pending uploads don't change the public page
            for key, value in package_fields.items():
                if value:
                    setattr(package, key, value)
        package.save()

    log_event(AuditEvent.IMPORT if source == "import" else AuditEvent.UPLOAD, request=request, user=user,
              package=package, version=version, filename=filename, via_token=identity.via_token,
              size=hashes.size, sha256=hashes.sha256, ecosystem=eco,
              **({"renamed_from": renamed_from} if renamed_from else {}))
    if renamed_from:
        log_event(AuditEvent.PACKAGE_RENAMED, request=request, user=user, package=package, version=version,
                  filename=filename, via_token=identity.via_token,
                  message=f"Invalid name {renamed_from!r} stored as {name!r}", renamed_from=renamed_from)
    pf.renamed_from = renamed_from
    pf.pending = not pv.approved
    pf.review = review   # waiting because the uploader is not a maintainer of the package
    return pf


def needs_approval(user, package, source):
    """Whether a new upload must wait for administrator approval (Admin -> Settings -> Upload approval)."""
    site = SiteSettings.get()
    if site.upload_approval == SiteSettings.APPROVAL_OFF or source == "import":
        return False
    if user is None or user.is_staff:
        return False
    if site.upload_approval == SiteSettings.APPROVAL_ALL:
        return True
    # "new packages": also covers further versions of a package that has not been approved yet
    return package is None or not package.versions.filter(approved=True).exists()


# --------------------------------------------------------------------------- Python


def publish_python_file(repository, fileobj, filename, identity, request=None, form=None, source="upload"):
    """Store a wheel or sdist. `form` is the twine upload form (QueryDict) when available."""
    form = form or {}
    filename = filename.replace("\\", "/").split("/")[-1]
    detected = ft.detect(filename, fileobj=fileobj)
    if detected is None:
        raise PublishError(_("Python repositories accept %(ext)s files.") % {"ext": ft.PYTHON_EXT_TEXT})
    if detected.ecosystem != PYTHON:
        raise PublishError(_("%(file)s is an npm package (it contains package.json and no Python packaging "
                             "files). Upload it to an npm repository.") % {"file": filename})
    kind = detected.kind
    original_filename = filename
    try:
        fn_name, fn_version, py_tag = md.parse_python_filename(filename)
        filename_error = ""
    except md.MetadataError as exc:
        fn_name = fn_version = py_tag = ""
        filename_error = str(exc)

    hashes = compute_hashes(fileobj)
    if hashes.size == 0:
        raise PublishError(_("Uploaded file is empty."))
    expected = form.get("sha256_digest") if hasattr(form, "get") else None
    if expected and expected.lower() != hashes.sha256:
        raise PublishError(_("The sha256 digest does not match the uploaded file."))

    try:
        meta = md.read_python_metadata(fileobj, filename) or {}
    except md.MetadataError as exc:
        raise PublishError(str(exc))

    def field(key):
        return meta.get(key) or (form.get(key) if hasattr(form, "get") else "") or ""

    name = field("name") or fn_name
    version = field("version") or fn_version
    if not name or not version:
        raise PublishError(filename_error or _("Cannot read the project name and version from %(file)r.") % {"file": filename})
    try:
        Version(version)
    except InvalidVersion:
        raise PublishError(_("Invalid PEP 440 version: %(version)r") % {"version": version})
    name, filename, py_tag, renamed_from = _fix_python_name(
        name, version, filename, fileobj, detected, fn_name, fn_version, py_tag, filename_error)

    requires = meta.get("requires_dist")
    if requires is None and hasattr(form, "getlist"):
        requires = form.getlist("requires_dist")
    deps = md.parse_requires_dist(requires or [])
    home = field("home_page")
    project_urls = meta.get("project_urls") or []
    repo_url = ""
    for entry in project_urls:
        label, _sep, url = entry.partition(",")
        url = url.strip()
        if not home and label.strip().lower() in ("homepage", "home", "documentation"):
            home = url
        if label.strip().lower() in ("source", "repository", "source code", "code"):
            repo_url = url
    stored_meta = {k: v for k, v in meta.items() if k != "description"}

    pf = _store(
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
        deps=deps, source=source, renamed_from=renamed_from,
    )
    pf.original_filename = original_filename if original_filename != pf.filename else ""
    return pf


def _same_version(a, b):
    try:
        return Version(a) == Version(b)
    except InvalidVersion:
        return a == b


def _fix_python_name(name, version, filename, fileobj, detected, fn_name, fn_version, py_tag, filename_error):
    """Return (name, filename, python_tag, renamed_from).

    pip finds files by the name and version in the file name, so the file name must agree with the package.
    When it does not (an invalid file name such as 'annotated_doc.whl', or a name/version that differs from
    the metadata inside the file) and the site allows renaming, the correct file name is rebuilt from the
    metadata ('annotated_doc-0.0.4-py3-none-any.whl'). An invalid project name is corrected as well.
    """
    rename = SiteSettings.get().rename_invalid_names
    renamed_from = ""
    if not md.valid_python_name(name):
        fixed = md.fix_python_name(name) if rename else ""
        if not fixed:
            raise PublishError(_("Invalid project name: %(name)r") % {"name": name})
        renamed_from, name = name, fixed

    matches = (not filename_error and normalize_name(PYTHON, fn_name) == normalize_name(PYTHON, name)
               and _same_version(fn_version, version))
    if matches:
        return name, filename, py_tag, renamed_from
    if not rename:
        raise PublishError(filename_error or _("Filename %(file)r does not match project %(name)r %(version)s.")
                           % {"file": filename, "name": name, "version": version})

    tags, build = "", ""
    if detected.kind == ft.WHEEL:
        try:
            tags, build = md.read_wheel_tags(fileobj)
        except md.MetadataError as exc:
            raise PublishError(str(exc))
        if not tags and not filename_error:  # keep the tags of a file name that was only partly wrong
            m = md.WHEEL_RE.match(filename)
            tags, build = f"{m.group('py')}-{m.group('abi')}-{m.group('plat')}", m.group("build") or ""
    try:
        filename = md.python_filename(detected.ext, name, version, tags, build)
    except md.MetadataError as exc:
        raise PublishError(f"{filename_error or _('Wrong file name.')} {exc}".strip())
    py_tag = tags.split("-")[0] if tags else "source"
    return name, filename, py_tag, renamed_from


def rename_note(pf):
    """Human-readable note about automatic renames of an uploaded file, or ''."""
    notes = []
    if getattr(pf, "original_filename", ""):
        notes.append(_("file %(old)r renamed to %(new)r") % {"old": pf.original_filename, "new": pf.filename})
    if getattr(pf, "renamed_from", ""):
        notes.append(_("invalid name %(old)r stored as %(new)r") % {"old": pf.renamed_from, "new": pf.version.package.name})
    if getattr(pf, "pending", False):
        notes.append(_("waiting for administrator approval before it becomes available"))
    return "; ".join(notes)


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
    renamed_from = ""
    if not md.valid_npm_name(name):
        fixed = md.fix_npm_name(name) if SiteSettings.get().rename_invalid_names else ""
        if not fixed:
            raise PublishError(_("Invalid npm package name: %(name)r") % {"name": name})
        renamed_from, name = name, fixed
        manifest = {**manifest, "name": fixed}
    if not version or not md._SEMVER_OK(version):
        raise PublishError(_("Invalid semver version: %(version)r") % {"version": version})
    fileobj = io.BytesIO(tarball_bytes)
    hashes = compute_hashes(fileobj)
    if hashes.size == 0:
        raise PublishError(_("Tarball is empty."))
    if expected_shasum and expected_shasum != hashes.sha1:
        raise PublishError(_("Tarball shasum does not match the manifest."))
    if expected_integrity and expected_integrity.startswith("sha512-") and expected_integrity != hashes.integrity:
        raise PublishError(_("Tarball integrity does not match the manifest."))
    fields = _npm_fields(manifest)
    pf = _store(
        repository, identity, request,
        name=name, version=version, filename=md.npm_tarball_filename(name, version), fileobj=fileobj,
        packagetype=PackageFile.TYPE_NPM, python_tag="", hashes=hashes,
        version_fields={"summary": fields["summary"], "metadata": _clean_manifest(manifest)},
        package_fields=fields, deps=md.npm_dependencies(manifest), source=source, renamed_from=renamed_from,
    )
    return pf


def rename_package(package, new_name, request=None):
    """Rename a package (administrators). Python file names are rewritten to match, npm tarballs get the new
    <name>-<version>.tgz name, and the old name is kept in original_name (npm requests for it still work)."""
    eco = package.ecosystem
    new_name = (new_name or "").strip()
    valid = md.valid_python_name if eco == PYTHON else md.valid_npm_name
    if not valid(new_name):
        raise PublishError(_("%(name)r is not a valid %(eco)s package name.")
                           % {"name": new_name, "eco": package.repository.get_ecosystem_display()})
    if new_name == package.name:
        raise PublishError(_("The package already has this name."))
    normalized = normalize_name(eco, new_name)
    if Package.objects.filter(repository=package.repository, normalized_name=normalized).exclude(pk=package.pk).exists():
        raise PublishError(_("Another package in %(repo)s is already called %(name)s.")
                           % {"repo": package.repository.slug, "name": new_name})

    old_name = package.name
    files = list(PackageFile.objects.filter(version__package=package).select_related("version"))
    new_filenames = {}
    for f in files:
        if eco == PYTHON:
            new_filenames[f.pk] = md.python_filename_for(f.filename, old_name, new_name)
        else:
            new_filenames[f.pk] = md.npm_tarball_filename(new_name, f.version.version)
    if eco == PYTHON:
        clash = (PackageFile.objects.filter(repository=package.repository, filename__in=new_filenames.values())
                 .exclude(version__package=package).values_list("filename", flat=True).first())
        if clash:
            raise PublishError(_("A file called %(file)s already exists in %(repo)s.")
                               % {"file": clash, "repo": package.repository.slug})

    with transaction.atomic():
        for f in files:
            f.filename = new_filenames[f.pk]
            f.save(update_fields=["filename"])
        if eco == NODE:
            for v in package.versions.all():
                if v.metadata and v.metadata.get("name"):
                    v.metadata = {**v.metadata, "name": new_name}
                    v.save(update_fields=["metadata"])
        package.original_name = package.original_name or old_name
        package.name = new_name
        package.normalized_name = normalized
        package.save()
    log_event(AuditEvent.PACKAGE_RENAMED, request=request, package=package,
              message=f"Renamed {old_name} to {new_name}", renamed_from=old_name)
    return package


def publish_npm(repository, url_name, body, identity, request=None):
    """Handle the JSON document `npm publish` PUTs to /<name>."""
    name = body.get("name") or url_name
    if name != url_name:
        raise PublishError(_("Package name in the document does not match the URL."))
    attachments = body.get("_attachments") or {}
    versions = body.get("versions") or {}
    if not attachments or not versions:
        raise PublishError(_("Only 'npm publish' is supported here. Use the web UI to deprecate, "
                             "unpublish or change dist-tags."), 400)
    published = []
    for version, manifest in versions.items():
        manifest = dict(manifest)
        manifest.setdefault("name", name)
        manifest.setdefault("version", version)
        key = f"{name}-{version}.tgz"
        att = attachments.get(key) or (next(iter(attachments.values())) if len(attachments) == 1 else None)
        if not att or "data" not in att:
            raise PublishError(_("Missing tarball attachment for version %(version)s.") % {"version": version})
        try:
            data = base64.b64decode(att["data"])
        except Exception:
            raise PublishError(_("Tarball attachment is not valid base64."))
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


def import_npm_tarball(repository, fileobj, identity, request=None, filename="", source="import"):
    """Store an npm tarball (.tgz or .tar.gz). The stored file is always named <name>-<version>.tgz.

    source: "import" (admin import: no approval) or "browser" (the Upload page: the approval rules apply)."""
    filename = filename or getattr(fileobj, "name", "") or ""
    filename = os.path.basename(filename.replace("\\", "/"))
    if filename:
        detected = ft.detect(filename, fileobj=fileobj)
        if detected is None:
            raise PublishError(_("npm repositories accept %(ext)s tarballs.") % {"ext": ft.NODE_EXT_TEXT})
        if detected.ecosystem != NODE:
            raise PublishError(_("%(file)s is a Python package (%(kind)s). Upload it to a Python repository.")
                               % {"file": filename, "kind": detected.label})
    manifest = md.read_npm_tarball(fileobj)
    fileobj.seek(0)
    pf = store_npm_version(repository, manifest, fileobj.read(), identity, request, source=source)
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


API_KEY_MESSAGE = gettext_lazy("An API key is required to install packages. Create one under API keys on the hub and "
                   "configure pip / npm with it (see the Getting started page).")


def check_read(identity, repository, install=False):
    """Read access to a repository. `install` is True for pip / npm requests (indexes, package documents,
    downloads), which must carry an API key when the site requires one."""
    if identity.error:
        return Decision(False, 401, identity.error)
    # downloads are covered by check_download when the access mode requires login; the explicit setting
    # also closes indexes and package documents to requests without an API key
    if install and not identity.via_token and SiteSettings.get().require_api_key:
        return Decision(False, 401, str(API_KEY_MESSAGE))
    if identity.user is None and SiteSettings.get().login_required:
        return Decision(False, 401, _("Authentication is required: use an API key."))
    if not can_read_repository(identity, repository):
        if identity.user is None:
            return Decision(False, 401, _("Authentication required for this repository."))
        return Decision(False, 403, _("You do not have access to this repository."))
    return Decision(True)


def check_download(request, identity, package=None, repository=None, install=False):
    """Download policy for a hosted package (or a repository when `package` is None)."""
    repository = repository or package.repository
    site = SiteSettings.get()
    if site.global_download_block:
        return Decision(False, 403, site.download_block_text)
    if BlockedIP.match(getattr(request, "client_ip", None), downloads=True):
        return Decision(False, 403, _("Downloads from your IP address have been blocked."))
    if identity.error:
        return Decision(False, 401, identity.error)
    if identity.user is None and site.download_login_required:
        return Decision(False, 401, _("Authentication is required to download packages."))
    if identity.user is not None and identity.user.download_blocked:
        return Decision(False, 403, _("Downloads have been disabled for your account."))
    if site.package_manager_only:
        decision = check_client(request, identity, repository, install)
        if not decision.allowed:
            return decision
    decision = check_read(identity, repository, install=install)
    if not decision.allowed:
        return decision
    if not repository.allow_downloads:
        return Decision(False, 403, _("Downloads from repository '%(repo)s' are disabled.") % {"repo": repository.slug})
    if package is not None and package.download_blocked:
        return Decision(False, 403, (_("Downloads of '%(name)s' are blocked: %(reason)s")
                                     % {"name": package.name, "reason": package.blocked_reason})
                        if package.blocked_reason else _("Downloads of '%(name)s' are blocked.") % {"name": package.name})
    return Decision(True)


def check_client(request, identity, repository, install):
    """Downloads only through package managers: pip / npm (as configured) for installs, nothing from a browser
    except for administrators."""
    if not install:
        if identity.user is not None and identity.user.is_staff:
            return Decision(True)
        return Decision(False, 403, _("Downloads are only available through package managers. Install the package "
                                      "with pip or npm (see Getting started)."))
    allowed = [c for c in clients.parse_allowed(SiteSettings.get().allowed_clients)
               if c in (clients.PYTHON_CLIENTS if repository.ecosystem == PYTHON else clients.NODE_CLIENTS)]
    client = clients.identify(request)
    if client not in allowed:
        return Decision(False, 403, _("Downloads are only available through %(clients)s. Scripted downloads are not "
                                      "allowed.") % {"clients": clients.describe(allowed)})
    return Decision(True)


def serve_package_file(request, identity, pf, install=False):
    """Run access checks, record the download and stream the file. Returns (response|None, Decision)."""
    package = pf.version.package
    if not pf.version.approved and not package.can_see_pending(identity.user):
        return None, Decision(False, 404, _("Not found."))
    decision = check_download(request, identity, package, install=install)
    if not decision.allowed:
        log_event(AuditEvent.DOWNLOAD_DENIED, request=request, user=identity.user, success=False,
                  package=package, version=pf.version.version, filename=pf.filename,
                  via_token=identity.via_token, message=decision.message)
        return None, decision
    try:
        handle = pf.file.open("rb")
    except FileNotFoundError:
        return None, Decision(False, 404, _("File is missing from storage."))

    PackageFile.objects.filter(pk=pf.pk).update(download_count=models.F("download_count") + 1)
    PackageVersion.objects.filter(pk=pf.version_id).update(download_count=models.F("download_count") + 1)
    Package.objects.filter(pk=package.pk).update(download_count=models.F("download_count") + 1)
    log_event(AuditEvent.DOWNLOAD, request=request, user=identity.user, package=package,
              version=pf.version.version, filename=pf.filename, via_token=identity.via_token)
    record_user_download(identity, pf)
    check_traffic(getattr(request, "client_ip", None), identity.user)

    resp = FileResponse(handle, as_attachment=True, filename=pf.filename, content_type=ft.content_type(pf.filename))
    resp["X-Checksum-Sha256"] = pf.sha256
    return resp, decision


def record_user_download(identity, pf):
    """Count a successful download against the user (per day) and the API key that made it."""
    if identity.user is None:
        return
    from tokens.models import APIToken

    from .models import UserDownloadDay

    day = timezone.localdate()
    key = 1 if identity.token is not None else 0
    changes = {"downloads": models.F("downloads") + 1, "bytes": models.F("bytes") + pf.size,
               "via_api_key": models.F("via_api_key") + key}
    rows = UserDownloadDay.objects.filter(user=identity.user, day=day)
    if not rows.update(**changes):
        try:
            with transaction.atomic():
                UserDownloadDay.objects.create(user=identity.user, day=day, downloads=1, bytes=pf.size, via_api_key=key)
        except IntegrityError:   # another request created today's row first
            rows.update(**changes)
    if identity.token is not None:
        APIToken.objects.filter(pk=identity.token.pk).update(download_count=models.F("download_count") + 1)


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
