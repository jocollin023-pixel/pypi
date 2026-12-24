from django.contrib import messages
from django.contrib.auth import login, update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy

from audit.models import AuditEvent
from audit.utils import log_event
from core.models import SiteSettings
from forum.models import Post, Topic
from registry.models import Package

from .forms import LoginForm, ProfileForm, RegisterForm
from .models import User


def register(request):
    if not SiteSettings.get().registration_open:
        messages.error(request, "Registration is currently closed. Ask an administrator for an account.")
        return redirect("accounts:login")
    if request.user.is_authenticated:
        return redirect("core:home")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        log_event(AuditEvent.REGISTER, request=request, user=user)
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        messages.success(request, f"Welcome, {user.username}! Create an API token to start using pip or npm.")
        return redirect("accounts:profile")
    return render(request, "accounts/register.html", {"form": form})


class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True


class PasswordResetView(auth_views.PasswordResetView):
    template_name = "accounts/password_reset.html"
    email_template_name = "accounts/email/password_reset.txt"
    subject_template_name = "accounts/email/password_reset_subject.txt"
    success_url = reverse_lazy("accounts:password_reset_done")

    def form_valid(self, form):
        log_event(AuditEvent.PASSWORD_RESET_REQUEST, request=self.request,
                  actor_name=form.cleaned_data["email"][:150])
        return super().form_valid(form)


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    template_name = "accounts/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:password_reset_complete")

    def form_valid(self, form):
        response = super().form_valid(form)
        log_event(AuditEvent.PASSWORD_RESET, request=self.request, user=form.user)
        return response


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Profile updated.")
        return redirect("accounts:profile")
    packages = Package.objects.filter(maintainers__user=request.user).select_related("repository")
    return render(request, "accounts/profile.html", {
        "form": form,
        "packages": packages[:10],
        "package_count": packages.count(),
        "download_total": packages.aggregate(s=Sum("download_count"))["s"] or 0,
        "token_count": request.user.api_tokens.active().count(),
        "recent_activity": AuditEvent.objects.filter(actor=request.user).exclude(
            action=AuditEvent.DOWNLOAD)[:10],
    })


@login_required
def security(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        log_event(AuditEvent.PASSWORD_CHANGE, request=request, user=user)
        messages.success(request, "Password changed.")
        return redirect("accounts:security")
    events = AuditEvent.objects.filter(actor=request.user, category="auth")[:25]
    return render(request, "accounts/security.html", {"form": form, "events": events})


@login_required
def my_packages(request):
    packages = (Package.objects.filter(maintainers__user=request.user).select_related("repository")
                .order_by("-updated_at"))
    return render(request, "accounts/my_packages.html", {"packages": packages})


def public_profile(request, username):
    profile_user = get_object_or_404(User, username=username)
    packages = (Package.objects.public().filter(maintainers__user=profile_user, repository__is_private=False)
                .select_related("repository").order_by("-download_count"))
    return render(request, "accounts/public_profile.html", {
        "profile_user": profile_user,
        "packages": packages,
        "topics": Topic.objects.filter(author=profile_user).order_by("-created_at")[:10],
        "post_count": Post.objects.filter(author=profile_user, is_removed=False).count(),
    })
