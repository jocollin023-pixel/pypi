from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.utils.translation import gettext_lazy as _

from audit.models import AuditEvent
from audit.utils import log_event
from registry.models import Repository

from .models import APIToken

EXPIRY_CHOICES = [("30", _("30 days")), ("90", _("90 days")), ("180", _("180 days")), ("365", _("1 year")), ("", _("Never"))]


class TokenForm(forms.Form):
    name = forms.CharField(max_length=80, label=_("Name"), help_text=_("What is this key for? e.g. “CI publish”"))
    scope = forms.ChoiceField(choices=APIToken.SCOPE_CHOICES, initial=APIToken.SCOPE_READ, label=_("Scope"))
    repository = forms.ModelChoiceField(queryset=Repository.objects.all(), required=False, label=_("Repository"),
                                        empty_label=_("All repositories"))
    expires_days = forms.ChoiceField(choices=EXPIRY_CHOICES, initial="90", required=False, label=_("Expiration"))


@login_required
def token_list(request):
    form = TokenForm(request.POST or None)
    new_token = None
    if request.method == "POST" and form.is_valid():
        token, raw = APIToken.issue(
            request.user, form.cleaned_data["name"], scope=form.cleaned_data["scope"],
            expires_days=form.cleaned_data["expires_days"] or None,
            repository=form.cleaned_data["repository"],
        )
        log_event(AuditEvent.TOKEN_CREATED, request=request, message=f"API key {token.prefix}… ({token.scope})")
        new_token = {"token": token, "raw": raw}
        form = TokenForm()
    tokens = request.user.api_tokens.select_related("repository", "created_by")
    return render(request, "tokens/token_list.html", {
        "form": form, "tokens": tokens, "new_token": new_token,
        "repositories": Repository.objects.all(),
    })


@login_required
@require_POST
def token_revoke(request, pk):
    token = get_object_or_404(APIToken, pk=pk, user=request.user)
    if token.is_active:
        token.revoke(by=request.user)
        log_event(AuditEvent.TOKEN_REVOKED, request=request, message=f"API key {token.prefix}… revoked")
        messages.success(request, _("API key “%(name)s” revoked.") % {"name": token.name})
    return redirect("tokens:list")
