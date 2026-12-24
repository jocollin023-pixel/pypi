import os
import re
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

PYTHON = "python"
NODE = "node"
ECOSYSTEM_CHOICES = [(PYTHON, "Python"), (NODE, "Node.js")]


def normalize_name(ecosystem, name):
    """PEP 503 normalisation for Python; npm names are already lower-case."""
    name = (name or "").strip()
    if ecosystem == PYTHON:
        return re.sub(r"[-_.]+", "-", name).lower()
    return name.lower()


class Repository(models.Model):
    name = models.CharField(_("name"), max_length=80)
    slug = models.SlugField(_("slug"), max_length=50, unique=True, help_text=_("Used in registry URLs."))
    ecosystem = models.CharField(_("ecosystem"), max_length=10, choices=ECOSYSTEM_CHOICES)
    description = models.TextField(_("description"), blank=True)
    is_private = models.BooleanField(_("private"), default=False, help_text=_("Reading requires membership or a scoped API key."))
    allow_uploads = models.BooleanField(_("allow uploads"), default=True)
    allow_downloads = models.BooleanField(_("allow downloads"), default=True)
    open_publishing = models.BooleanField(
        _("open publishing"), default=True, help_text=_("Any registered user may publish new package names.")
    )
    quota_mb = models.PositiveIntegerField(_("quota (MB)"), null=True, blank=True, help_text=_("Storage quota (empty = unlimited)."))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["ecosystem", "name"]
        verbose_name = _("repository")
        verbose_name_plural = _("repositories")

    def __str__(self):
        return f"{self.name} ({self.get_ecosystem_display()})"

    @property
    def is_python(self):
        return self.ecosystem == PYTHON

    @property
    def is_node(self):
        return self.ecosystem == NODE

    def storage_used(self):
        return PackageFile.objects.filter(repository=self).aggregate(s=models.Sum("size"))["s"] or 0

    def registry_path(self):
        if self.is_python:
            return reverse("pypi:simple_index", args=[self.slug])
        return reverse("npm:root", args=[self.slug])


class RepositoryMember(models.Model):
    ROLE_READ = "read"
    ROLE_WRITE = "write"
    ROLE_ADMIN = "admin"
    ROLE_CHOICES = [(ROLE_READ, _("Read")), (ROLE_WRITE, _("Write (publish)")), (ROLE_ADMIN, _("Admin"))]

    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="repository_roles")
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default=ROLE_READ)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("repository", "user")]

    def __str__(self):
        return f"{self.user} @ {self.repository.slug}: {self.role}"


class PackageQuerySet(models.QuerySet):
    def public(self):
        """Packages with at least one approved version (what pip, npm and visitors may see)."""
        return self.filter(models.Exists(PackageVersion.objects.filter(package=models.OuterRef("pk"), approved=True)))


class Package(models.Model):
    objects = PackageQuerySet.as_manager()

    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="packages")
    name = models.CharField(max_length=214)
    normalized_name = models.CharField(max_length=214, db_index=True)
    summary = models.CharField(max_length=512, blank=True)
    description = models.TextField(blank=True)
    description_content_type = models.CharField(max_length=80, blank=True)
    homepage = models.URLField(max_length=500, blank=True)
    repository_url = models.CharField(max_length=500, blank=True)
    license = models.CharField(max_length=200, blank=True)
    author = models.CharField(max_length=200, blank=True)
    keywords = models.CharField(max_length=500, blank=True)
    dist_tags = models.JSONField(default=dict, blank=True)
    original_name = models.CharField(
        max_length=255, blank=True,
        help_text="The name the package had before it was renamed (automatically for an invalid name, or by an "
                  "administrator). npm requests for this name still find the package.")

    download_blocked = models.BooleanField(default=False)
    blocked_reason = models.CharField(max_length=255, blank=True)

    download_count = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["normalized_name"]
        unique_together = [("repository", "normalized_name")]

    def __str__(self):
        return self.name

    @classmethod
    def lookup(cls, repository, name):
        """The package called `name`, or the one that was renamed from `name`."""
        eco = repository.ecosystem
        normalized = normalize_name(eco, name)
        package = cls.objects.filter(repository=repository, normalized_name=normalized).first()
        if package is None and name:
            for candidate in cls.objects.filter(repository=repository).exclude(original_name=""):
                if normalize_name(eco, candidate.original_name) == normalized:
                    return candidate
        return package

    @property
    def ecosystem(self):
        return self.repository.ecosystem

    def get_absolute_url(self):
        return reverse("registry:package_detail", args=[self.repository.slug, self.name])

    def latest_version(self, include_pending=False):
        from .versioning import latest

        tag = (self.dist_tags or {}).get("latest")
        versions = [v for v in self.versions.all() if include_pending or v.approved]
        if tag:
            for v in versions:
                if v.version == tag:
                    return v
        return latest(versions, ecosystem=self.ecosystem)

    def sorted_versions(self, include_pending=False, uploader=None):
        """uploader: also include the versions waiting for approval that this user uploaded."""
        from .versioning import sort_versions

        uid = uploader.pk if uploader is not None and uploader.is_authenticated else None
        versions = [v for v in self.versions.all()
                    if include_pending or v.approved or (uid is not None and v.uploaded_by_id == uid)]
        return sort_versions(versions, ecosystem=self.ecosystem, reverse=True)

    def can_see_pending(self, user):
        """Administrators and the package's maintainers can see versions waiting for approval."""
        return bool(user and user.is_authenticated and (user.is_staff or self.is_maintainer(user)))

    def is_maintainer(self, user):
        if not user or not user.is_authenticated:
            return False
        return self.maintainers.filter(user=user).exists()

    def is_owner(self, user):
        if not user or not user.is_authenticated:
            return False
        return self.maintainers.filter(user=user, role=PackageMaintainer.ROLE_OWNER).exists()

    def total_size(self):
        return PackageFile.objects.filter(version__package=self).aggregate(s=models.Sum("size"))["s"] or 0


class PackageMaintainer(models.Model):
    ROLE_OWNER = "owner"
    ROLE_MAINTAINER = "maintainer"
    ROLE_CHOICES = [(ROLE_OWNER, _("Owner")), (ROLE_MAINTAINER, _("Maintainer"))]

    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name="maintainers")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="maintained")
    role = models.CharField(max_length=12, choices=ROLE_CHOICES, default=ROLE_MAINTAINER)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("package", "user")]
        ordering = ["role", "added_at"]


class PackageVersion(models.Model):
    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name="versions")
    version = models.CharField(max_length=128)
    summary = models.CharField(max_length=512, blank=True)
    requires_python = models.CharField(max_length=100, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    yanked = models.BooleanField(default=False)
    yanked_reason = models.CharField(max_length=255, blank=True)
    approved = models.BooleanField(
        default=True, db_index=True,
        help_text="False while an upload waits for administrator approval (hidden from pip / npm and the site).")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    download_count = models.PositiveBigIntegerField(default=0)

    class Meta:
        unique_together = [("package", "version")]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.package.name} {self.version}"

    def get_absolute_url(self):
        return reverse("registry:version_detail", args=[self.package.repository.slug, self.package.name, self.version])


class Dependency(models.Model):
    KIND_RUNTIME = "runtime"
    KIND_DEV = "dev"
    KIND_PEER = "peer"
    KIND_OPTIONAL = "optional"
    KIND_CHOICES = [(KIND_RUNTIME, _("Runtime")), (KIND_DEV, _("Development")), (KIND_PEER, _("Peer")),
                    (KIND_OPTIONAL, _("Optional / extra"))]

    version = models.ForeignKey(PackageVersion, on_delete=models.CASCADE, related_name="dependencies")
    name = models.CharField(max_length=214)
    normalized_name = models.CharField(max_length=214, db_index=True)
    specifier = models.CharField(max_length=255, blank=True)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=KIND_RUNTIME)
    marker = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["kind", "normalized_name"]

    def __str__(self):
        return f"{self.name} {self.specifier}".strip()


def package_upload_to(instance, filename):
    pkg = instance.version.package
    return os.path.join("packages", pkg.repository.slug, pkg.normalized_name.replace("/", "__"), filename)


class PackageFile(models.Model):
    TYPE_WHEEL = "bdist_wheel"
    TYPE_SDIST = "sdist"
    TYPE_NPM = "npm"
    TYPE_CHOICES = [(TYPE_WHEEL, _("Wheel")), (TYPE_SDIST, _("Source distribution")), (TYPE_NPM, _("npm tarball"))]

    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="files")
    version = models.ForeignKey(PackageVersion, on_delete=models.CASCADE, related_name="files")
    filename = models.CharField(max_length=255)
    file = models.FileField(upload_to=package_upload_to, max_length=500)
    packagetype = models.CharField(max_length=16, choices=TYPE_CHOICES)
    python_version = models.CharField(max_length=50, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64)
    sha1 = models.CharField(max_length=40, blank=True)
    integrity = models.CharField(max_length=120, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    download_count = models.PositiveBigIntegerField(default=0)

    class Meta:
        # Python filenames are unique per repository (checked on upload); npm scoped packages
        # can share a tarball basename (@a/x-1.0.0.tgz vs @b/x-1.0.0.tgz), so uniqueness is per version.
        unique_together = [("version", "filename")]
        indexes = [models.Index(fields=["repository", "filename"])]
        ordering = ["packagetype", "filename"]

    def __str__(self):
        return self.filename


@receiver(post_delete, sender=PackageFile)
def _remove_stored_file(sender, instance, **kwargs):
    if instance.file:
        try:
            instance.file.storage.delete(instance.file.name)
        except Exception:
            pass


class ImportJob(models.Model):
    SOURCE_UPLOAD = "upload"
    SOURCE_PYPI = "pypi"
    SOURCE_NPM = "npm"
    SOURCE_TOOL = "tool"
    SOURCE_FOLDER = "folder"
    SOURCE_CHOICES = [(SOURCE_UPLOAD, _("File upload")), (SOURCE_FOLDER, _("Import folder")),
                      (SOURCE_TOOL, _("Import tool / CLI")),
                      (SOURCE_PYPI, _("PyPI (upstream)")), (SOURCE_NPM, _("npm registry (upstream)"))]
    STATUS_RUNNING = "running"
    STATUS_DONE = "done"
    STATUS_PARTIAL = "partial"
    STATUS_FAILED = "failed"

    source = models.CharField(max_length=10, choices=SOURCE_CHOICES)
    repository = models.ForeignKey(Repository, on_delete=models.CASCADE)
    query = models.TextField(blank=True)
    status = models.CharField(max_length=10, default=STATUS_RUNNING)
    STATUS_LABELS = {STATUS_RUNNING: _("running"), STATUS_DONE: _("done"), STATUS_PARTIAL: _("partial"),
                     STATUS_FAILED: _("failed")}
    imported = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0, help_text="Number of items to process (0 if unknown).")
    current = models.CharField(max_length=255, blank=True, help_text="Item being processed right now.")
    log = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    STALLED_AFTER = timedelta(minutes=10)

    class Meta:
        ordering = ["-created_at"]

    def write(self, line):
        self.log += line.rstrip() + "\n"

    @property
    def done(self):
        return self.imported + self.skipped + self.failed

    @property
    def percent(self):
        if self.status != self.STATUS_RUNNING:
            return 100
        return min(99, int(self.done * 100 / self.total)) if self.total else 0

    @property
    def is_running(self):
        return self.status == self.STATUS_RUNNING

    @property
    def status_label(self):
        return self.STATUS_LABELS.get(self.status, self.status)

    @property
    def is_stalled(self):
        """Still "running" but not updated for a while: the server was probably restarted during the import."""
        return self.is_running and self.updated_at is not None and \
            timezone.now() - self.updated_at > self.STALLED_AFTER


class MissingRequest(models.Model):
    """A package that pip or npm asked this hub for and that is not hosted (one row per name and repository).

    npm also asks for every optional dependency of a package, including the builds for other platforms, so this
    shows what a client needed, not only what it failed to install. Only requests from package managers are
    recorded, so browsers and scripts can't fill the list."""

    repository = models.ForeignKey(Repository, on_delete=models.CASCADE, related_name="missing_requests")
    name = models.CharField(max_length=214)
    normalized_name = models.CharField(max_length=214)
    count = models.PositiveIntegerField(default=0)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(default=timezone.now)
    last_client = models.CharField(max_length=255, blank=True, help_text="User-Agent of the latest request.")

    class Meta:
        unique_together = [("repository", "normalized_name")]
        ordering = ["-last_seen"]

    def __str__(self):
        return f"{self.repository.slug}/{self.name} ({self.count})"


class UserDownloadDay(models.Model):
    """Successful package downloads per user and day.

    Kept for good, unlike the audit log's download events (pruned by prune_audit). Only downloads by a known
    user are counted: with an API key, or logged in to the website. When "Require API key to install" is on,
    every pip / npm download is counted here.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="download_days")
    day = models.DateField(db_index=True)
    downloads = models.PositiveIntegerField(default=0)
    bytes = models.PositiveBigIntegerField(default=0)
    via_api_key = models.PositiveIntegerField(default=0, help_text="How many of the downloads used an API key.")

    class Meta:
        unique_together = [("user", "day")]
        ordering = ["-day"]

    def __str__(self):
        return f"{self.user} {self.day}: {self.downloads}"
