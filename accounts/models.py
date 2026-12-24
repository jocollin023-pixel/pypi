from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone


class User(AbstractUser):
    email = models.EmailField("email address", unique=True)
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

    REQUIRED_FIELDS = ["email"]

    class Meta:
        ordering = ["username"]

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
