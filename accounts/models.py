import hashlib
import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.urls import reverse
from django.utils import timezone


def avatar_upload_to(instance, filename):
    # A new name each time, so browsers never show a cached old picture.
    return f"avatars/{instance.pk}-{uuid.uuid4().hex[:12]}.webp"


class User(AbstractUser):
    # Optional: empty addresses are stored as NULL so that several accounts can leave it blank.
    email = models.EmailField("email address", unique=True, null=True, blank=True)
    avatar = models.ImageField(upload_to=avatar_upload_to, blank=True, max_length=200)
    bio = models.TextField(blank=True, max_length=1000)
    website = models.URLField(blank=True)
    location = models.CharField(max_length=100, blank=True)

    is_suspended = models.BooleanField(default=False)
    suspended_reason = models.CharField(max_length=255, blank=True)
    suspended_at = models.DateTimeField(null=True, blank=True)
    download_blocked = models.BooleanField(
        default=False, help_text="When set, this user cannot download any package."
    )
    upload_blocked = models.BooleanField(
        default=False, help_text="When set, this user cannot upload or publish packages."
    )

    REQUIRED_FIELDS = []

    class Meta:
        ordering = ["username"]

    def save(self, *args, **kwargs):
        if not self.email:
            self.email = None
        super().save(*args, **kwargs)

    @property
    def avatar_url(self):
        if not self.avatar:
            return ""
        version = hashlib.sha1(self.avatar.name.encode()).hexdigest()[:8]
        return f"{reverse('accounts:avatar', args=[self.username])}?v={version}"

    @property
    def avatar_initial(self):
        return (self.username or "?")[:1].upper()

    def suspend(self, reason=""):
        self.is_suspended = True
        self.suspended_reason = reason
        self.suspended_at = timezone.now()
        self.save(update_fields=["is_suspended", "suspended_reason", "suspended_at"])

    def unsuspend(self):
        self.is_suspended = False
        self.suspended_reason = ""
        self.suspended_at = None
        self.save(update_fields=["is_suspended", "suspended_reason", "suspended_at"])

    @property
    def can_act(self):
        return self.is_active and not self.is_suspended
