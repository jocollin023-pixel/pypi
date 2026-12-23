from datetime import timedelta

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.utils import timezone

from audit.models import AuditEvent
from core.models import SiteSettings

from .models import User


class RegisterForm(UserCreationForm):
    email = forms.EmailField(required=True)

    class Meta:
        model = User
        fields = ("username", "email")

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email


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

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Another account uses this email.")
        return email
