import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

TOKEN_PREFIX = "phub_"


def hash_token(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class APITokenQuerySet(models.QuerySet):
    def active(self):
        now = timezone.now()
        return self.filter(revoked_at__isnull=True).filter(
            models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now)
        )


class APIToken(models.Model):
    SCOPE_READ = "read"
    SCOPE_PUBLISH = "publish"
    SCOPE_CHOICES = [
        (SCOPE_READ, _("Read (install / download)")),
        (SCOPE_PUBLISH, _("Publish (read + upload)")),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_tokens")
    name = models.CharField(max_length=80)
    prefix = models.CharField(max_length=16, db_index=True)
    key_hash = models.CharField(max_length=64, unique=True)
    scope = models.CharField(max_length=16, choices=SCOPE_CHOICES, default=SCOPE_READ)
    repository = models.ForeignKey(
        "registry.Repository", null=True, blank=True, on_delete=models.CASCADE,
        help_text=_("Restrict the key to a single repository (optional)."),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text=_("Set when an administrator issued the key on the user's behalf."),
    )
    expires_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    last_used_ip = models.GenericIPAddressField(null=True, blank=True)
    use_count = models.PositiveIntegerField(default=0)
    download_count = models.PositiveIntegerField(default=0, help_text=_("Package files downloaded with this key."))
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    objects = APITokenQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.prefix}…)"

    @classmethod
    def issue(cls, user, name, scope=SCOPE_READ, expires_days=None, repository=None, created_by=None):
        """Create a token and return (token, raw_key). The raw key is never stored."""
        raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
        token = cls.objects.create(
            user=user,
            name=name,
            prefix=raw[: len(TOKEN_PREFIX) + 6],
            key_hash=hash_token(raw),
            scope=scope,
            repository=repository,
            created_by=created_by,
            expires_at=(timezone.now() + timedelta(days=int(expires_days))) if expires_days else None,
        )
        return token, raw

    @classmethod
    def lookup(cls, raw):
        if not raw:
            return None
        try:
            return cls.objects.select_related("user", "repository").get(key_hash=hash_token(raw.strip()))
        except cls.DoesNotExist:
            return None

    @property
    def is_expired(self):
        return self.expires_at is not None and self.expires_at <= timezone.now()

    @property
    def is_revoked(self):
        return self.revoked_at is not None

    @property
    def is_active(self):
        return not self.is_revoked and not self.is_expired

    @property
    def status(self):
        if self.is_revoked:
            return "revoked"
        if self.is_expired:
            return "expired"
        return "active"

    @property
    def can_publish(self):
        return self.scope == self.SCOPE_PUBLISH

    def allows_repository(self, repository):
        return self.repository_id is None or self.repository_id == repository.pk

    def revoke(self, by=None):
        self.revoked_at = timezone.now()
        self.revoked_by = by
        self.save(update_fields=["revoked_at", "revoked_by"])

    def touch(self, ip):
        now = timezone.now()
        # Avoid a write on every request: refresh at most once a minute.
        if self.last_used_at is None or (now - self.last_used_at).total_seconds() > 60:
            APIToken.objects.filter(pk=self.pk).update(
                last_used_at=now, last_used_ip=ip, use_count=models.F("use_count") + 1
            )
