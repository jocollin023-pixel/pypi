from datetime import timedelta

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.utils import timezone

from audit.models import AuditEvent
from core.models import SiteSettings

from .avatars import ACCEPT, process_avatar
from .models import User

EMAIL_HELP = "Optional. Only used to send you a password reset link; without it, ask an administrator."


def clean_optional_email(email, exclude_pk=None):
    email = (email or "").strip().lower()
    if not email:
        return None
    others = User.objects.filter(email__iexact=email)
    if exclude_pk is not None:
        others = others.exclude(pk=exclude_pk)
    if others.exists():
        raise forms.ValidationError("Another account already uses this email.")
    return email


class RegisterForm(UserCreationForm):
    email = forms.EmailField(required=False, help_text=EMAIL_HELP)

    class Meta:
        model = User
        fields = ("username", "email")

    def clean_email(self):
        return clean_optional_email(self.cleaned_data.get("email"))


class LoginForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        "suspended": "This account has been suspended%(reason)s. Contact the administrators.",
        "locked": "Too many failed login attempts from your address. Try again in 15 minutes.",
    }

    def clean(self):
        ip = getattr(self.request, "client_ip", None)
        if ip:
            limit = SiteSettings.get().max_failed_logins
            recent = AuditEvent.objects.filter(action=AuditEvent.LOGIN_FAILED, ip=ip,
                                               created_at__gte=timezone.now() - timedelta(minutes=15)).count()
            if limit and recent >= limit:
                raise forms.ValidationError(self.error_messages["locked"], code="locked")
        # A suspended user's password is still checked first so we don't leak account state.
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        if username and password:
            user = User.objects.filter(username=username).first()
            if user is not None and user.is_suspended and user.check_password(password):
                reason = f" ({user.suspended_reason})" if user.suspended_reason else ""
                raise forms.ValidationError(self.error_messages["suspended"], code="suspended",
                                            params={"reason": reason})
        return super().clean()


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ("first_name", "last_name", "email", "bio", "website", "location")
        widgets = {"bio": forms.Textarea(attrs={"rows": 4})}
        help_texts = {"email": EMAIL_HELP}

    def clean_email(self):
        return clean_optional_email(self.cleaned_data.get("email"), exclude_pk=self.instance.pk)


class AvatarForm(forms.Form):
    avatar = forms.FileField(label="Profile picture", widget=forms.ClearableFileInput(attrs={"accept": ACCEPT}),
                             help_text="PNG, JPEG, GIF or WebP, up to 5 MB. It is cropped to a square.")

    def clean_avatar(self):
        return process_avatar(self.cleaned_data["avatar"])
