from django import forms

from accounts.forms import PhoneField
from accounts.models import user_id_validator
from core.models import BlockedIP, SiteSettings
from registry.clients import CLIENT_CHOICES, parse_allowed
from registry.models import Repository, RepositoryMember
from tokens.models import APIToken
from tokens.views import EXPIRY_CHOICES


class SiteSettingsForm(forms.ModelForm):
    allowed_clients = forms.MultipleChoiceField(
        choices=CLIENT_CHOICES, widget=forms.CheckboxSelectMultiple, required=False,
        label="Allowed install clients",
        help_text="Package managers that may download when \"downloads only through package managers\" is on. "
                  "pip and uv download Python packages; npm, Yarn, pnpm and Bun download npm packages.")

    class Meta:
        model = SiteSettings
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and not self.is_bound:
            self.initial["allowed_clients"] = parse_allowed(self.instance.allowed_clients)

    def clean_allowed_clients(self):
        return ",".join(self.cleaned_data["allowed_clients"])


class RepositoryForm(forms.ModelForm):
    class Meta:
        model = Repository
        fields = ("name", "slug", "ecosystem", "description", "is_private", "allow_uploads", "allow_downloads",
                  "open_publishing", "quota_mb")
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
    username = forms.CharField(max_length=150, label="User ID", validators=[user_id_validator],
                               help_text="English letters and numbers only")
    name = forms.CharField(max_length=150)
    phone = PhoneField(help_text="")
    password = forms.CharField(widget=forms.PasswordInput, min_length=8)
    is_staff = forms.BooleanField(required=False, label="Administrator")


class ImportUploadForm(forms.Form):
    repository = forms.ModelChoiceField(queryset=Repository.objects.all())


class ImportFolderForm(forms.Form):
    AFTER_CHOICES = [("move", "Move to the _imported folder"), ("keep", "Leave in place"), ("delete", "Delete")]
    python_repository = forms.ModelChoiceField(queryset=Repository.objects.filter(ecosystem="python"),
                                               required=False, label="Python files go to")
    node_repository = forms.ModelChoiceField(queryset=Repository.objects.filter(ecosystem="node"),
                                             required=False, label="npm files go to")
    after = forms.ChoiceField(choices=AFTER_CHOICES, initial="move", widget=forms.RadioSelect,
                              label="After a file is imported (or already present)",
                              help_text="Files that fail are always left in place.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field, slug in (("python_repository", "pypi"), ("node_repository", "npm")):
            qs = self.fields[field].queryset
            self.fields[field].initial = (qs.filter(slug=slug).first() or qs.first())
