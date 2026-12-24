import hashlib
import re
import uuid

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AbstractUser, UserManager
from django.core.validators import RegexValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


def avatar_upload_to(instance, filename):
    # A new name each time, so browsers never show a cached old picture.
    return f"avatars/{instance.pk}-{uuid.uuid4().hex[:12]}.webp"


USER_ID_HELP = _("Your identity on this site, used to log in. English letters and numbers only (A-Z, a-z, 0-9).")
user_id_validator = RegexValidator(
    r"^[A-Za-z0-9]+\Z", _("A user ID may contain only English letters (A-Z, a-z) and numbers (0-9)."), "invalid_user_id")

PHONE_HELP = _("Numbers only, any length (a leading + is allowed). Spaces and dashes are ignored.")
phone_validator = RegexValidator(r"^\+?[0-9]+\Z", _("Enter a phone number using numbers only."), "invalid_phone")
_PHONE_SEPARATORS = re.compile(r"[\s().\-]")


def normalize_phone(value):
    """Drop spaces, dots, dashes and brackets: "+1 (555) 010-2030" -> "+15550102030"."""
    return _PHONE_SEPARATORS.sub("", value or "")


class HubUserManager(UserManager):
    """Django's manager without the email address: create_user(user_id, password, **fields)."""

    def _create_user_object(self, username, email, password, **extra_fields):
        if not username:
            raise ValueError("The user ID must be set")
        user = self.model(username=self.model.normalize_username(username), **extra_fields)
        user.password = make_password(password)
        return user

    def create_user(self, username, password=None, **extra_fields):
        return super().create_user(username, None, password, **extra_fields)

    def create_superuser(self, username, password=None, **extra_fields):
        return super().create_superuser(username, None, password, **extra_fields)

    async def acreate_user(self, username, password=None, **extra_fields):
        return await super().acreate_user(username, None, password, **extra_fields)

    async def acreate_superuser(self, username, password=None, **extra_fields):
        return await super().acreate_superuser(username, None, password, **extra_fields)


class User(AbstractUser):
    username = models.CharField(_("user ID"), max_length=150, unique=True, validators=[user_id_validator],
                                help_text=USER_ID_HELP, error_messages={"unique": _("That user ID is already taken.")})
    name = models.CharField(_("name"), max_length=150, blank=True)
    phone = models.CharField(_("phone number"), max_length=32, blank=True, validators=[phone_validator],
                             help_text=PHONE_HELP)
    # No email address and no first / last name: the user ID is the identity, "name" is how people are shown.
    email = None
    first_name = None
    last_name = None
    avatar = models.ImageField(upload_to=avatar_upload_to, blank=True, max_length=200)
    bio = models.TextField(_("about you"), blank=True, max_length=1000)
    website = models.URLField(_("website"), blank=True)
    location = models.CharField(_("location"), max_length=100, blank=True)

    is_suspended = models.BooleanField(default=False)
    suspended_reason = models.CharField(max_length=255, blank=True)
    suspended_at = models.DateTimeField(null=True, blank=True)
    download_blocked = models.BooleanField(
        default=False, help_text=_("When set, this user cannot download any package.")
    )
    upload_blocked = models.BooleanField(
        default=False, help_text=_("When set, this user cannot upload or publish packages.")
    )

    EMAIL_FIELD = None
    REQUIRED_FIELDS = ["name", "phone"]   # asked for by createsuperuser

    objects = HubUserManager()

    class Meta:
        ordering = ["username"]

    def clean(self):
        AbstractBaseUser.clean(self)      # AbstractUser.clean() would normalise the (removed) email
        self.phone = normalize_phone(self.phone)

    def get_full_name(self):
        return self.name.strip()

    def get_short_name(self):
        return self.name.strip() or self.username

    def email_user(self, *args, **kwargs):
        raise NotImplementedError("Accounts have no email address.")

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
