import ipaddress

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

SETTINGS_CACHE_KEY = "core:site-settings"
BLOCKLIST_CACHE_KEY = "core:ip-blocklist"


class SiteSettings(models.Model):
    """Singleton holding runtime-tunable settings (edited from the admin console)."""

    site_name = models.CharField(max_length=80, default="Python & Node Hub")
    registration_open = models.BooleanField(default=True)
    announcement = models.CharField(max_length=300, blank=True, help_text="Banner shown on every page.")

    # Download controls
    global_download_block = models.BooleanField(
        default=False, help_text="Refuse every package download (all repositories)."
    )
    download_block_message = models.CharField(
        max_length=200, default="Downloads are temporarily disabled by the administrators."
    )
    ACCESS_PUBLIC = "public"
    ACCESS_DOWNLOADS = "downloads"
    ACCESS_PRIVATE = "private"
    ACCESS_CHOICES = [
        (ACCESS_PUBLIC, "Public: anyone can browse and download"),
        (ACCESS_DOWNLOADS, "Login required to download (browsing stays public)"),
        (ACCESS_PRIVATE, "Login required for everything (web pages, indexes and downloads)"),
    ]
    access_mode = models.CharField(
        "authentication", max_length=12, choices=ACCESS_CHOICES, default=ACCESS_PUBLIC,
        help_text="Whether visitors must log in (web) or present an API token (pip / npm). "
                  "Private repositories always require authentication.",
    )
    require_api_key = models.BooleanField(
        "require API key to install", default=False,
        help_text="pip and npm must send an API key token (any scope) to install packages: indexes, package "
                  "documents and downloads. The Getting started page then shows install commands that include "
                  "the key. Always on when the authentication setting requires login for downloads.",
    )

    # Traffic monitoring
    monitor_window_minutes = models.PositiveIntegerField(default=10)
    max_downloads_per_window = models.PositiveIntegerField(
        default=300, help_text="Downloads from a single IP inside the window before it is flagged."
    )
    max_distinct_packages_per_window = models.PositiveIntegerField(
        default=100, help_text="Distinct packages from a single IP inside the window before it is flagged."
    )
    auto_block = models.BooleanField(default=False, help_text="Automatically block IPs that get flagged.")
    auto_block_hours = models.PositiveIntegerField(default=24)

    # Security
    max_failed_logins = models.PositiveIntegerField(
        default=10, help_text="Failed logins per IP in 15 minutes before login is refused."
    )
    max_upload_mb = models.PositiveIntegerField(default=200)

    # Downloads only through package managers (anti-scraping)
    package_manager_only = models.BooleanField(
        "downloads only through package managers", default=False,
        help_text="Package files can only be downloaded by pip / npm installs. Browsers, curl, wget and scraping "
                  "scripts are refused, and the download buttons on package pages are hidden (administrators "
                  "keep them). Combine with traffic monitoring below to catch scrapers that fake a client.")
    allowed_clients = models.CharField(
        "allowed install clients", max_length=100, default="pip,npm",
        help_text="Package managers allowed to download when the setting above is on.")

    # Upload moderation
    APPROVAL_OFF = "off"
    APPROVAL_NEW = "new"
    APPROVAL_ALL = "all"
    APPROVAL_CHOICES = [
        (APPROVAL_OFF, "No approval: uploads are available immediately"),
        (APPROVAL_NEW, "New packages from users need administrator approval"),
        (APPROVAL_ALL, "Every upload from users (new packages and new versions) needs approval"),
    ]
    upload_approval = models.CharField(
        max_length=8, choices=APPROVAL_CHOICES, default=APPROVAL_OFF,
        help_text="Uploads waiting for approval are hidden from pip, npm and the package pages until an "
                  "administrator approves them (Admin -> Approvals). Uploads by administrators and admin imports "
                  "never need approval.")

    # Packages
    rename_invalid_names = models.BooleanField(
        default=True,
        help_text="When a package has an invalid name (e.g. legacy npm names with capitals such as JSONStream, "
                  "or a Python file whose name does not match its metadata), store it under a corrected valid "
                  "name instead of rejecting it. The original name is kept, and npm requests for it still work.")

    class Meta:
        verbose_name = "site settings"
        verbose_name_plural = "site settings"

    def __str__(self):
        return "Site settings"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)
        cache.delete(SETTINGS_CACHE_KEY)

    @property
    def login_required(self):
        return self.access_mode == self.ACCESS_PRIVATE

    @property
    def download_login_required(self):
        return self.access_mode in (self.ACCESS_DOWNLOADS, self.ACCESS_PRIVATE)

    @property
    def api_key_required(self):
        """Whether pip / npm need an API key token to install (explicit setting or implied by access mode)."""
        return self.require_api_key or self.download_login_required

    def api_key_required_for(self, repository):
        return self.api_key_required or repository.is_private

    @classmethod
    def get(cls):
        obj = cache.get(SETTINGS_CACHE_KEY)
        if obj is None:
            obj, _ = cls.objects.get_or_create(pk=1)
            cache.set(SETTINGS_CACHE_KEY, obj, 30)
        return obj


class BlockedIPQuerySet(models.QuerySet):
    def active(self):
        now = timezone.now()
        return self.filter(models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now))


class BlockedIP(models.Model):
    SCOPE_ALL = "all"
    SCOPE_DOWNLOADS = "downloads"
    SCOPE_CHOICES = [(SCOPE_ALL, "Entire site"), (SCOPE_DOWNLOADS, "Package downloads only")]

    network = models.CharField(max_length=64, help_text="Single IP (10.0.0.5) or CIDR range (10.0.0.0/24).")
    scope = models.CharField(max_length=16, choices=SCOPE_CHOICES, default=SCOPE_DOWNLOADS)
    reason = models.CharField(max_length=255, blank=True)
    automatic = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    objects = BlockedIPQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "blocked IP"

    def __str__(self):
        return self.network

    def clean(self):
        try:
            self.network = str(ipaddress.ip_network(self.network.strip(), strict=False))
        except ValueError as exc:
            raise ValidationError({"network": "Enter a valid IP address or CIDR range."}) from exc

    @property
    def is_active(self):
        return self.expires_at is None or self.expires_at > timezone.now()

    @classmethod
    def blocklist(cls):
        """[(ip_network, scope)] for currently active blocks (cached briefly)."""
        items = cache.get(BLOCKLIST_CACHE_KEY)
        if items is None:
            items = []
            for net, scope, expires in cls.objects.active().values_list("network", "scope", "expires_at"):
                try:
                    items.append((ipaddress.ip_network(net, strict=False), scope, expires))
                except ValueError:
                    continue
            cache.set(BLOCKLIST_CACHE_KEY, items, 15)
        now = timezone.now()
        return [(n, s) for n, s, e in items if e is None or e > now]

    @classmethod
    def match(cls, ip, downloads=False):
        """Return the scope that blocks `ip`, or None."""
        if not ip:
            return None
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return None
        for net, scope in cls.blocklist():
            if addr.version == net.version and addr in net:
                if scope == cls.SCOPE_ALL or downloads:
                    return scope
        return None


@receiver([post_save, post_delete], sender=BlockedIP)
def _invalidate_blocklist(**kwargs):
    # Signals (unlike save()/delete() overrides) also fire for queryset.delete(), e.g. admin bulk delete.
    cache.delete(BLOCKLIST_CACHE_KEY)


class TrafficAlert(models.Model):
    KIND_RATE = "download_rate"
    KIND_DISTINCT = "distinct_packages"
    KIND_CHOICES = [(KIND_RATE, "High download rate"), (KIND_DISTINCT, "Many distinct packages")]

    ip = models.GenericIPAddressField()
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    kind = models.CharField(max_length=32, choices=KIND_CHOICES)
    count = models.PositiveIntegerField()
    threshold = models.PositiveIntegerField()
    window_minutes = models.PositiveIntegerField()
    auto_blocked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    acknowledged = models.BooleanField(default=False)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()} from {self.ip}"


class FAQ(models.Model):
    """A question on the FAQ page. Answers are Markdown; {HUB} is replaced by the hub's address."""

    SECTIONS = [
        ("start", "Getting started"),
        ("install", "Installing packages"),
        ("publish", "Publishing packages"),
        ("account", "Accounts & API tokens"),
        ("access", "Blocks & access problems"),
        ("forum", "Forum & help"),
    ]

    section = models.CharField(max_length=20, choices=SECTIONS, default="start")
    question = models.CharField(max_length=255)
    answer = models.TextField(help_text="Markdown. {HUB} is replaced by this hub's address, e.g. {HUB}/docs/.")
    order = models.PositiveIntegerField(default=0, help_text="Lower numbers come first within the section.")
    is_published = models.BooleanField("published", default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order", "id"]
        verbose_name = "FAQ entry"
        verbose_name_plural = "FAQ entries"

    def __str__(self):
        return self.question

    @classmethod
    def section_rank(cls, key):
        return [k for k, _ in cls.SECTIONS].index(key) if key in dict(cls.SECTIONS) else len(cls.SECTIONS)
