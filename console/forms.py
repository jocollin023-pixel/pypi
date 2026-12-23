from django import forms

from core.models import BlockedIP, SiteSettings
from registry.models import Repository, RepositoryMember
from tokens.models import APIToken
from tokens.views import EXPIRY_CHOICES


class SiteSettingsForm(forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = "__all__"


class RepositoryForm(forms.ModelForm):
    class Meta:
        model = Repository
        fields = ("name", "slug", "ecosystem", "description", "is_private", "allow_uploads", "allow_downloads",
                  "open_publishing", "quota_mb", "upstream_url")
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class MemberForm(forms.Form):
    username = forms.CharField(max_length=150)
    role = forms.ChoiceField(choices=RepositoryMember.ROLE_CHOICES)


class BlockIPForm(forms.ModelForm):
    hours = forms.IntegerField(required=False, min_value=1, label="Duration (hours)",
                               help_text="Leave empty for a permanent block.")

    class Meta:
        model = BlockedIP
        fields = ("network", "scope", "reason")


class IssueTokenForm(forms.Form):
    name = forms.CharField(max_length=80, initial="Issued by administrator")
    scope = forms.ChoiceField(choices=APIToken.SCOPE_CHOICES)
    repository = forms.ModelChoiceField(queryset=Repository.objects.all(), required=False,
                                        empty_label="All repositories")
    expires_days = forms.ChoiceField(choices=EXPIRY_CHOICES, initial="90", required=False, label="Expiration")


class CreateUserForm(forms.Form):
    username = forms.CharField(max_length=150)
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput, min_length=8)
    is_staff = forms.BooleanField(required=False, label="Administrator")


class ImportUpstreamForm(forms.Form):
    MODE_CHOICES = [("latest", "Latest version"), ("all", "All versions (newest 20)")]
    repository = forms.ModelChoiceField(queryset=Repository.objects.all())
    names = forms.CharField(widget=forms.Textarea(attrs={"rows": 6, "placeholder": "requests\nflask==3.0.0\n\nlodash\n@types/node@20.11.0"}),
                            help_text="One package per line. Pin with name==1.2 (Python) or name@1.2 (npm).")
    mode = forms.ChoiceField(choices=MODE_CHOICES)


class ImportUploadForm(forms.Form):
    repository = forms.ModelChoiceField(queryset=Repository.objects.all())
