from datetime import timedelta

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.utils import timezone

from audit.models import AuditEvent
from core.models import SiteSettings

from .avatars import ACCEPT, process_avatar
from .models import PHONE_HELP, User, normalize_phone, phone_validator

NAME_HELP = "Shown next to your user ID on your profile, packages and posts."


class PhoneField(forms.CharField):
    """Accepts "+1 (555) 010-2030" and stores "+15550102030"."""

    def __init__(self, **kwargs):
        kwargs.setdefault("max_length", 40)
        kwargs.setdefault("label", "Phone number")
        kwargs.setdefault("help_text", PHONE_HELP)
        super().__init__(**kwargs)
        self.widget.attrs.update({"type": "tel", "autocomplete": "tel", "inputmode": "tel"})

    def to_python(self, value):
        return normalize_phone(super().to_python(value))

    def validate(self, value):
        super().validate(value)
        if value:
            phone_validator(value)


class RegisterForm(UserCreationForm):
    name = forms.CharField(max_length=150, help_text=NAME_HELP, widget=forms.TextInput(attrs={"autocomplete": "name"}))
    phone = PhoneField()

    class Meta:
        model = User
        fields = ("username", "name", "phone")
        labels = {"username": "User ID"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update({"autocapitalize": "none", "pattern": "[A-Za-z0-9]+",
                                                     "title": "English letters and numbers only"})
        for field in self.fields.values():   # a plain form: rules show up as errors only when broken
            field.help_text = ""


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
        fields = ("name", "phone", "bio", "website", "location")
        widgets = {"bio": forms.Textarea(attrs={"rows": 4})}
        help_texts = {"name": NAME_HELP, "phone": "Only you and the administrators can see it. " + PHONE_HELP}
        field_classes = {"phone": PhoneField}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].required = True
        self.fields["phone"].required = True


class AvatarForm(forms.Form):
    avatar = forms.FileField(label="Profile picture", widget=forms.ClearableFileInput(attrs={"accept": ACCEPT}),
                             help_text="PNG, JPEG, GIF or WebP, up to 5 MB. It is cropped to a square.")

    def clean_avatar(self):
        return process_avatar(self.cleaned_data["avatar"])
