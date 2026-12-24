import ipaddress

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone
from django.utils.translation import gettext, gettext_noop
from django.utils.translation import gettext_lazy as _

SETTINGS_CACHE_KEY = "core:site-settings"
BLOCKLIST_CACHE_KEY = "core:ip-blocklist"


DEFAULT_BLOCK_MESSAGE = gettext_noop("Downloads are temporarily disabled by the administrators.")

class SiteSettings(models.Model):
    """Singleton holding runtime-tunable settings (edited from the admin console)."""

    site_name = models.CharField(_("site name"), max_length=80, default="Python & Node Hub")
    language = models.CharField(_("language"), max_length=8, choices=[("en", "English"), ("ru", "Русский")], default="en",
                                help_text=_("Language of the whole site, for every visitor."))
    registration_open = models.BooleanField(_("registration open"), default=True)
    announcement = models.CharField(_("announcement"), max_length=300, blank=True, help_text=_("Banner shown on every page."))

    # Download controls
    global_download_block = models.BooleanField(
        _("global download block"), default=False, help_text=_("Refuse every package download (all repositories).")
    )
    download_block_message = models.CharField(
        _("download block message"), max_length=200, default=DEFAULT_BLOCK_MESSAGE
    )

    @property
    def download_block_text(self):
        """The message shown when all downloads are blocked: the default one in the site language."""
        msg = self.download_block_message
        return gettext(msg) if msg == DEFAULT_BLOCK_MESSAGE else msg
    ACCESS_PUBLIC = "public"
    ACCESS_DOWNLOADS = "downloads"
    ACCESS_PRIVATE = "private"
    ACCESS_CHOICES = [
        (ACCESS_PUBLIC, _("Public: anyone can browse and download")),
        (ACCESS_DOWNLOADS, _("Login required to download (browsing stays public)")),
        (ACCESS_PRIVATE, _("Login required for everything (web pages, indexes and downloads)")),
    ]
    access_mode = models.CharField(
        _("authentication"), max_length=12, choices=ACCESS_CHOICES, default=ACCESS_PUBLIC,
        help_text=_("Whether visitors must log in (web) or present an API key (pip / npm). "
                    "Private repositories always require authentication."),
    )
    require_api_key = models.BooleanField(
        _("require API key to install"), default=False,
        help_text=_("pip and npm must send an API key (any scope) to install packages: indexes, package "
                    "documents and downloads. The Getting started page then shows install commands that include "
                    "the key. Always on when the authentication setting requires login for downloads."),
    )

    # Traffic monitoring
    monitor_window_minutes = models.PositiveIntegerField(_("monitor window (minutes)"), default=10)
    max_downloads_per_window = models.PositiveIntegerField(
        _("max downloads per window"), default=300,
        help_text=_("Downloads from a single IP inside the window before it is flagged.")
    )
    max_distinct_packages_per_window = models.PositiveIntegerField(
        _("max distinct packages per window"), default=100,
        help_text=_("Distinct packages from a single IP inside the window before it is flagged.")
    )
    auto_block = models.BooleanField(_("auto-block"), default=False, help_text=_("Automatically block IPs that get flagged."))
    auto_block_hours = models.PositiveIntegerField(_("auto-block hours"), default=24)

    # Security
    max_failed_logins = models.PositiveIntegerField(
        _("max failed logins"), default=10, help_text=_("Failed logins per IP in 15 minutes before login is refused.")
    )
    max_upload_mb = models.PositiveIntegerField(_("max upload size (MB)"), default=200)

    # Downloads only through package managers (anti-scraping)
    package_manager_only = models.BooleanField(
        _("downloads only through package managers"), default=False,
        help_text=_("Package files can only be downloaded by pip / npm installs. Browsers, curl, wget and scraping "
                    "scripts are refused, and the download buttons on package pages are hidden (administrators "
                    "keep them). Combine with traffic monitoring below to catch scrapers that fake a client."))
    allowed_clients = models.CharField(
        _("allowed install clients"), max_length=100, default="pip,npm",
        help_text=_("Package managers allowed to download when the setting above is on."))

    # Upload moderation
    APPROVAL_OFF = "off"
    APPROVAL_NEW = "new"
    APPROVAL_ALL = "all"
    APPROVAL_CHOICES = [
        (APPROVAL_OFF, _("No approval: uploads are available immediately")),
        (APPROVAL_NEW, _("New packages from users need administrator approval")),
        (APPROVAL_ALL, _("Every upload from users (new packages and new versions) needs approval")),
    ]
    upload_approval = models.CharField(
        _("upload approval"), max_length=8, choices=APPROVAL_CHOICES, default=APPROVAL_OFF,
        help_text=_("Uploads waiting for approval are hidden from pip, npm and the package pages until an "
                    "administrator approves them (Admin → Approvals). Uploads by administrators and admin imports "
                    "never need approval."))

    # Packages
    rename_invalid_names = models.BooleanField(
        _("rename invalid names"), default=True,
        help_text=_("When a package has an invalid name (e.g. legacy npm names with capitals such as JSONStream, "
                    "or a Python file whose name does not match its metadata), store it under a corrected valid "
                    "name instead of rejecting it. The original name is kept, and npm requests for it still work."))

    class Meta:
        verbose_name = _("site settings")
        verbose_name_plural = _("site settings")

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
        """Whether pip / npm need an API key to install (explicit setting or implied by access mode)."""
        return self.require_api_key or self.download_login_required

    def api_key_required_for(self, repository):
        return self.api_key_required or repository.is_private

    @classmethod
    def get(cls):
        obj = cache.get(SETTINGS_CACHE_KEY)
        if obj is None:
            obj, _created = cls.objects.get_or_create(pk=1)
            cache.set(SETTINGS_CACHE_KEY, obj, 30)
        return obj


class BlockedIPQuerySet(models.QuerySet):
    def active(self):
        now = timezone.now()
        return self.filter(models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now))


class BlockedIP(models.Model):
    SCOPE_ALL = "all"
    SCOPE_DOWNLOADS = "downloads"
    SCOPE_CHOICES = [(SCOPE_ALL, _("Entire site")), (SCOPE_DOWNLOADS, _("Package downloads only"))]

    network = models.CharField(_("network"), max_length=64, help_text=_("Single IP (10.0.0.5) or CIDR range (10.0.0.0/24)."))
    scope = models.CharField(_("scope"), max_length=16, choices=SCOPE_CHOICES, default=SCOPE_DOWNLOADS)
    reason = models.CharField(_("reason"), max_length=255, blank=True)
    automatic = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    objects = BlockedIPQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("blocked IP")

    def __str__(self):
        return self.network

    def clean(self):
        try:
            self.network = str(ipaddress.ip_network(self.network.strip(), strict=False))
        except ValueError as exc:
            raise ValidationError({"network": _("Enter a valid IP address or CIDR range.")}) from exc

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
    KIND_CHOICES = [(KIND_RATE, _("High download rate")), (KIND_DISTINCT, _("Many distinct packages"))]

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
        ("start", _("Getting started")),
        ("install", _("Installing packages")),
        ("publish", _("Publishing packages")),
        ("account", _("Accounts & API keys")),
        ("access", _("Blocks & access problems")),
        ("forum", _("Forum & help")),
    ]

    section = models.CharField(_("section"), max_length=20, choices=SECTIONS, default="start")
    question = models.CharField(_("question"), max_length=255)
    answer = models.TextField(_("answer"), help_text=_("Markdown. {HUB} is replaced by this hub's address, e.g. {HUB}/docs/."))
    order = models.PositiveIntegerField(_("order"), default=0, help_text=_("Lower numbers come first within the section."))
    is_published = models.BooleanField(_("published"), default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order", "id"]
        verbose_name = _("FAQ entry")
        verbose_name_plural = _("FAQ entries")

    def __str__(self):
        return self.question

    @classmethod
    def section_rank(cls, key):
        return [k for k, _label in cls.SECTIONS].index(key) if key in dict(cls.SECTIONS) else len(cls.SECTIONS)
