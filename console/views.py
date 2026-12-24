import csv
import os
from datetime import datetime, time, timedelta
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Max, Q, Sum
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils import translation
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.utils.translation import gettext_lazy
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from accounts.models import User
from audit.models import AuditEvent
from audit.utils import log_event
from core.models import FAQ, BlockedIP, SiteSettings, TrafficAlert
from registry import importers
from registry import missing as missing_report
from registry.models import (UserDownloadDay, NODE, PYTHON, Dependency, ImportJob, MissingRequest, Package, PackageFile,
                             PackageVersion, Repository, RepositoryMember)
from registry.views import daily_series
from tokens.models import APIToken

from .forms import (BlockIPForm, CreateUserForm, ImportFolderForm, ImportUploadForm, IssueTokenForm, MemberForm, RepositoryForm,
                    SiteSettingsForm)


def staff_required(view):
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_staff:
            return HttpResponseForbidden(_("Administrators only."))
        return view(request, *args, **kwargs)
    return wrapper


def _downloads():
    return AuditEvent.objects.filter(action=AuditEvent.DOWNLOAD)


# --------------------------------------------------------------------------- dashboard


@staff_required
def dashboard(request):
    now = timezone.now()
    dl = _downloads()
    series = daily_series(dl, 30)
    py_series = daily_series(dl.filter(repository__ecosystem=PYTHON), 30)
    node_series = daily_series(dl.filter(repository__ecosystem=NODE), 30)
    peak = max([s["count"] for s in series] or [0]) or 1
    for s, p, n in zip(series, py_series, node_series):
        s["py_pct"] = round(p["count"] * 100 / peak)
        s["node_pct"] = round(n["count"] * 100 / peak)
        s["py"] = p["count"]
        s["node"] = n["count"]
    since24 = now - timedelta(hours=24)
    ctx = {
        "series": series,
        "counts": {
            "users": User.objects.count(),
            "suspended": User.objects.filter(is_suspended=True).count(),
            "python": Package.objects.filter(repository__ecosystem=PYTHON).count(),
            "node": Package.objects.filter(repository__ecosystem=NODE).count(),
            "versions": PackageVersion.objects.count(),
            "files": PackageFile.objects.count(),
            "storage": PackageFile.objects.aggregate(s=Sum("size"))["s"] or 0,
            "tokens": APIToken.objects.active().count(),
            "dl_24h": dl.filter(created_at__gte=since24).count(),
            "dl_7d": dl.filter(created_at__gte=now - timedelta(days=7)).count(),
            "dl_30d": sum(s["count"] for s in series),
            "denied_24h": AuditEvent.objects.filter(action=AuditEvent.DOWNLOAD_DENIED, created_at__gte=since24).count(),
            "uploads_7d": AuditEvent.objects.filter(action__in=[AuditEvent.UPLOAD, AuditEvent.IMPORT],
                                                    created_at__gte=now - timedelta(days=7)).count(),
            "failed_logins_24h": AuditEvent.objects.filter(action__in=[AuditEvent.LOGIN_FAILED,
                                                                       AuditEvent.TOKEN_AUTH_FAILED],
                                                           created_at__gte=since24).count(),
            "blocked_ips": BlockedIP.objects.active().count(),
        },
        "top_packages": (dl.filter(created_at__gte=now - timedelta(days=7))
                         .values("package_name", "package_id", "repository__slug", "repository__ecosystem")
                         .annotate(n=Count("id")).order_by("-n")[:10]),
        "top_ips": (dl.filter(created_at__gte=since24).exclude(ip__isnull=True).values("ip")
                    .annotate(n=Count("id"), pkgs=Count("package_name", distinct=True)).order_by("-n")[:10]),
        "alerts": TrafficAlert.objects.filter(acknowledged=False).select_related("user")[:10],
        "recent_uploads": AuditEvent.objects.filter(action__in=[AuditEvent.UPLOAD, AuditEvent.IMPORT])[:8],
        "site": SiteSettings.get(),
    }
    blocked = {str(n.network_address) for n, _ in BlockedIP.blocklist() if n.num_addresses == 1}
    ctx["blocked_set"] = blocked
    return render(request, "console/dashboard.html", ctx)


# --------------------------------------------------------------------------- traffic


def _traffic_rows(hours, limit=200):
    since = timezone.now() - timedelta(hours=hours)
    rows = list(
        AuditEvent.objects.filter(action__in=[AuditEvent.DOWNLOAD, AuditEvent.DOWNLOAD_DENIED],
                                  created_at__gte=since)
        .exclude(ip__isnull=True).values("ip")
        .annotate(downloads=Count("id", filter=Q(action=AuditEvent.DOWNLOAD)),
                  denied=Count("id", filter=Q(action=AuditEvent.DOWNLOAD_DENIED)),
                  packages=Count("package_name", distinct=True), last=Max("created_at"),
                  users=Count("actor", distinct=True))
        .order_by("-downloads")[:limit]
    )
    site = SiteSettings.get()
    window_since = timezone.now() - timedelta(minutes=site.monitor_window_minutes)
    recent = dict(_downloads().filter(created_at__gte=window_since).exclude(ip__isnull=True)
                  .values_list("ip").annotate(n=Count("id")))
    for r in rows:
        r["blocked"] = BlockedIP.match(r["ip"], downloads=True)
        r["window"] = recent.get(r["ip"], 0)
        r["hot"] = r["window"] >= site.max_downloads_per_window * 0.5
        # order_by() clears Meta.ordering, which would otherwise be added to SELECT DISTINCT.
        names = list(AuditEvent.objects.filter(ip=r["ip"], actor__isnull=False, created_at__gte=since)
                     .order_by().values_list("actor_name", flat=True).distinct()[:3])
        r["usernames"] = names
    return rows


@staff_required
def traffic(request):
    hours = int(request.GET.get("hours", 24)) if request.GET.get("hours", "24").isdigit() else 24
    hours = max(1, min(hours, 24 * 30))
    since = timezone.now() - timedelta(hours=hours)
    per_minute = []
    start = timezone.now() - timedelta(minutes=59)
    start = start.replace(second=0, microsecond=0)
    events = _downloads().filter(created_at__gte=start).values_list("created_at", flat=True)
    buckets = [0] * 60
    for ts in events:
        idx = int((ts - start).total_seconds() // 60)
        if 0 <= idx < 60:
            buckets[idx] += 1
    peak = max(buckets) or 1
    for i, n in enumerate(buckets):
        per_minute.append({"label": (start + timedelta(minutes=i)).strftime("%H:%M"), "count": n,
                           "pct": round(n * 100 / peak)})
    ctx = {
        "rows": _traffic_rows(hours),
        "hours": hours,
        "per_minute": per_minute,
        "alerts": TrafficAlert.objects.select_related("user", "acknowledged_by")[:50],
        "site": SiteSettings.get(),
        "recent_downloads": _downloads().filter(created_at__gte=since).select_related("package")[:30],
    }
    return render(request, "console/traffic.html", ctx)


@staff_required
def traffic_json(request):
    hours = 1
    rows = _traffic_rows(hours, limit=20)
    for r in rows:
        r["last"] = r["last"].isoformat() if r["last"] else None
    now = timezone.now()
    return JsonResponse({
        "time": now.isoformat(),
        "last_minute": _downloads().filter(created_at__gte=now - timedelta(minutes=1)).count(),
        "last_hour": _downloads().filter(created_at__gte=now - timedelta(hours=1)).count(),
        "open_alerts": TrafficAlert.objects.filter(acknowledged=False).count(),
        "rows": rows,
    })


@staff_required
@require_POST
def alert_ack(request, pk):
    alert = get_object_or_404(TrafficAlert, pk=pk)
    alert.acknowledged = True
    alert.acknowledged_by = request.user
    alert.save(update_fields=["acknowledged", "acknowledged_by"])
    messages.success(request, _("Alert for %(ip)s acknowledged.") % {"ip": alert.ip})
    return redirect(request.POST.get("next") or "console:traffic")


@staff_required
@require_POST
def alert_ack_all(request):
    n = TrafficAlert.objects.filter(acknowledged=False).update(acknowledged=True, acknowledged_by=request.user)
    messages.success(request, ngettext("%(n)d alert acknowledged.", "%(n)d alerts acknowledged.", n) % {"n": n})
    return redirect("console:traffic")


# --------------------------------------------------------------------------- IP blocking


@staff_required
def ip_blocks(request):
    form = BlockIPForm(request.POST or None, initial={"network": request.GET.get("ip", ""),
                                                      "scope": BlockedIP.SCOPE_DOWNLOADS})
    if request.method == "POST" and form.is_valid():
        block = form.save(commit=False)
        try:
            block.clean()
        except ValidationError as exc:
            form.add_error("network", exc.message_dict.get("network", ["Invalid"])[0])
        else:
            block.created_by = request.user
            hours = form.cleaned_data.get("hours")
            if hours:
                block.expires_at = timezone.now() + timedelta(hours=hours)
            block.save()
            log_event(AuditEvent.IP_BLOCKED, request=request, message=f"{block.network} ({block.scope}) "
                      f"{block.reason}".strip(), blocked=block.network)
            messages.success(request, _("%(network)s blocked.") % {"network": block.network})
            return redirect(request.POST.get("next") or "console:ip_blocks")
    show = request.GET.get("show", "active")
    qs = BlockedIP.objects.select_related("created_by")
    if show == "active":
        qs = qs.active()
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(request, "console/ip_blocks.html", {"form": form, "page": page, "show": show})


@staff_required
@require_POST
def ip_quick_block(request):
    ip = request.POST.get("ip", "").strip()
    block = BlockedIP(network=ip, scope=request.POST.get("scope", BlockedIP.SCOPE_DOWNLOADS),
                      reason=request.POST.get("reason", "Blocked from traffic monitor")[:255],
                      created_by=request.user)
    try:
        block.clean()
    except ValidationError:
        messages.error(request, _("Invalid IP: %(ip)s") % {"ip": ip})
        return redirect(request.POST.get("next") or "console:traffic")
    hours = request.POST.get("hours")
    if hours and hours.isdigit():
        block.expires_at = timezone.now() + timedelta(hours=int(hours))
    block.save()
    log_event(AuditEvent.IP_BLOCKED, request=request, message=f"{block.network} ({block.scope})", blocked=ip)
    messages.success(request, _("%(network)s blocked.") % {"network": ip})
    return redirect(request.POST.get("next") or "console:traffic")


@staff_required
@require_POST
def ip_unblock(request, pk):
    block = get_object_or_404(BlockedIP, pk=pk)
    log_event(AuditEvent.IP_UNBLOCKED, request=request, message=block.network)
    block.delete()
    messages.success(request, _("%(network)s unblocked.") % {"network": block.network})
    return redirect(request.POST.get("next") or "console:ip_blocks")


@staff_required
@require_POST
def ip_unblock_address(request):
    ip = request.POST.get("ip", "")
    removed = 0
    for b in BlockedIP.objects.active():
        if b.network in (ip, f"{ip}/32", f"{ip}/128"):
            b.delete()
            removed += 1
    if removed:
        log_event(AuditEvent.IP_UNBLOCKED, request=request, message=ip)
        messages.success(request, _("%(network)s unblocked.") % {"network": ip})
    else:
        messages.info(request, _("%(ip)s is blocked by a range rule; remove it on the IP blocks page.") % {"ip": ip})
    return redirect(request.POST.get("next") or "console:traffic")


# --------------------------------------------------------------------------- users


@staff_required
def users(request):
    qs = User.objects.annotate(package_count=Count("maintained", distinct=True),
                               token_count=Count("api_tokens", filter=Q(api_tokens__revoked_at__isnull=True),
                                                 distinct=True))
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(username__icontains=q) | Q(name__icontains=q) | Q(phone__icontains=q))
    status = request.GET.get("status", "")
    if status == "suspended":
        qs = qs.filter(is_suspended=True)
    elif status == "staff":
        qs = qs.filter(is_staff=True)
    elif status == "download_blocked":
        qs = qs.filter(download_blocked=True)
    page = Paginator(qs.order_by("-date_joined"), 50).get_page(request.GET.get("page"))
    since = timezone.localdate() - timedelta(days=29)
    counts = dict(UserDownloadDay.objects.filter(user__in=list(page), day__gte=since).values("user")
                  .annotate(n=Sum("downloads")).values_list("user", "n"))
    for u in page:
        u.downloads_30d = counts.get(u.pk, 0)
    form = CreateUserForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        if User.objects.filter(username__iexact=d["username"]).exists():
            messages.error(request, _("That user ID is already taken."))
        else:
            u = User.objects.create_user(d["username"], d["password"], name=d["name"], phone=d["phone"],
                                         is_staff=d["is_staff"])
            log_event(AuditEvent.USER_UPDATED, request=request, target_user=u, message="User created by admin")
            messages.success(request, _("User %(user)s created.") % {"user": u.username})
            return redirect("console:user_detail", pk=u.pk)
    return render(request, "console/users.html", {"page": page, "q": q, "status": status, "form": form})


USER_PACKAGES_PER_PAGE = 15


@staff_required
def user_detail(request, pk):
    u = get_object_or_404(User, pk=pk)
    token_form = IssueTokenForm()
    issued = request.session.pop("issued_token", None)
    since = timezone.now() - timedelta(days=30)
    ips = (AuditEvent.objects.filter(actor=u, created_at__gte=since).exclude(ip__isnull=True).values("ip")
           .annotate(n=Count("id"), last=Max("created_at")).order_by("-last")[:15])
    return render(request, "console/user_detail.html", {
        "u": u,
        "tokens": u.api_tokens.select_related("repository", "created_by"),
        "token_form": token_form,
        "issued": issued,
        "packages": Paginator(Package.objects.filter(maintainers__user=u).select_related("repository").order_by("name"),
                              USER_PACKAGES_PER_PAGE).get_page(request.GET.get("pkg")),
        "memberships": RepositoryMember.objects.filter(user=u).select_related("repository"),
        "events": AuditEvent.objects.filter(Q(actor=u) | Q(target_user=u))[:40],
        "ips": ips,
        "downloads": user_download_totals(u),
        "download_days": u.download_days.all()[:14],
    })


@staff_required
@require_POST
def user_action(request, pk):
    u = get_object_or_404(User, pk=pk)
    action = request.POST.get("action")
    if u == request.user and action in ("suspend", "toggle_staff"):
        messages.error(request, _("You cannot do that to your own account."))
        return redirect("console:user_detail", pk=pk)
    if action == "suspend":
        reason = request.POST.get("reason", "")[:255]
        u.suspend(reason)
        revoke = request.POST.get("revoke_tokens") == "on"
        if revoke:
            for t in u.api_tokens.active():
                t.revoke(by=request.user)
        log_event(AuditEvent.USER_SUSPENDED, request=request, target_user=u,
                  message=reason + (" (API keys revoked)" if revoke else ""))
        messages.success(request, _("%(user)s suspended.") % {"user": u.username})
    elif action == "unsuspend":
        u.unsuspend()
        log_event(AuditEvent.USER_UNSUSPENDED, request=request, target_user=u)
        messages.success(request, _("%(user)s reinstated.") % {"user": u.username})
    elif action == "toggle_staff":
        u.is_staff = not u.is_staff
        u.save(update_fields=["is_staff"])
        log_event(AuditEvent.USER_UPDATED, request=request, target_user=u,
                  message=f"Administrator: {u.is_staff}")
    elif action == "toggle_upload_block":
        u.upload_blocked = not u.upload_blocked
        u.save(update_fields=["upload_blocked"])
        log_event(AuditEvent.USER_UPDATED, request=request, target_user=u,
                  message=f"Uploads {'blocked' if u.upload_blocked else 'allowed'} for {u.username}")
        messages.success(request, (_("Uploads blocked for %(user)s.") if u.upload_blocked else _("Uploads allowed for %(user)s.")) % {"user": u.username})
    elif action == "toggle_download_block":
        u.download_blocked = not u.download_blocked
        u.save(update_fields=["download_blocked"])
        log_event(AuditEvent.DOWNLOADS_BLOCKED if u.download_blocked else AuditEvent.DOWNLOADS_UNBLOCKED,
                  request=request, target_user=u, message=f"User {u.username}")
        messages.success(request, (_("Downloads blocked for %(user)s.") if u.download_blocked else _("Downloads allowed for %(user)s.")) % {"user": u.username})
    elif action == "issue_token":
        form = IssueTokenForm(request.POST)
        if form.is_valid():
            token, raw = APIToken.issue(u, form.cleaned_data["name"], scope=form.cleaned_data["scope"],
                                        expires_days=form.cleaned_data["expires_days"] or None,
                                        repository=form.cleaned_data["repository"], created_by=request.user)
            log_event(AuditEvent.TOKEN_CREATED, request=request, target_user=u,
                      message=f"API key {token.prefix}… issued to {u.username} by admin")
            request.session["issued_token"] = {"raw": raw, "name": token.name}
            messages.success(request, _("API key issued. Copy it now: it will not be shown again."))
    elif action == "revoke_token":
        t = get_object_or_404(APIToken, pk=request.POST.get("token_id"), user=u)
        t.revoke(by=request.user)
        log_event(AuditEvent.TOKEN_REVOKED, request=request, target_user=u, message=f"API key {t.prefix}… revoked by admin")
        messages.success(request, "API key revoked.")
    elif action == "revoke_all_tokens":
        n = 0
        for t in u.api_tokens.active():
            t.revoke(by=request.user)
            n += 1
        log_event(AuditEvent.TOKEN_REVOKED, request=request, target_user=u, message=f"{n} API keys revoked by admin")
        messages.success(request, ngettext("%(n)d API key revoked.", "%(n)d API keys revoked.", n) % {"n": n})
    elif action == "set_password":
        pw = request.POST.get("password", "")
        if len(pw) < 8:
            messages.error(request, _("Password must be at least 8 characters."))
        else:
            u.set_password(pw)
            u.save()
            log_event(AuditEvent.USER_UPDATED, request=request, target_user=u, message="Password reset by admin")
            messages.success(request, _("Password updated."))
    return redirect("console:user_detail", pk=pk)


@staff_required
def tokens(request):
    qs = APIToken.objects.select_related("user", "repository", "created_by")
    status = request.GET.get("status", "active")
    if status == "active":
        qs = qs.active()
    elif status == "revoked":
        qs = qs.filter(revoked_at__isnull=False)
    elif status == "expired":
        qs = qs.filter(revoked_at__isnull=True, expires_at__lte=timezone.now())
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(user__username__icontains=q) | Q(name__icontains=q) | Q(prefix__icontains=q))
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(request, "console/tokens.html", {"page": page, "status": status, "q": q})


@staff_required
@require_POST
def token_revoke(request, pk):
    t = get_object_or_404(APIToken, pk=pk)
    if t.is_active:
        t.revoke(by=request.user)
        log_event(AuditEvent.TOKEN_REVOKED, request=request, target_user=t.user,
                  message=f"API key {t.prefix}… revoked by admin")
        messages.success(request, "API key revoked.")
    return redirect(request.POST.get("next") or "console:tokens")


# --------------------------------------------------------------------------- packages


@staff_required
def packages(request):
    site = SiteSettings.get()
    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("global_block", "global_unblock"):
            site.global_download_block = action == "global_block"
            if request.POST.get("message"):
                site.download_block_message = request.POST["message"][:200]
            site.save()
            log_event(AuditEvent.DOWNLOADS_BLOCKED if site.global_download_block else AuditEvent.DOWNLOADS_UNBLOCKED,
                      request=request, message="Global download switch")
            messages.success(request, _("All downloads are now BLOCKED.") if site.global_download_block
                             else _("All downloads are now allowed."))
            return redirect("console:packages")
        ids = request.POST.getlist("ids")
        selected = Package.objects.filter(pk__in=ids)
        if request.POST.get("scope") == "filtered":
            selected = _filtered_packages(request.POST)
        n = selected.count()
        if action == "block":
            reason = request.POST.get("reason", "")[:255]
            selected.update(download_blocked=True, blocked_reason=reason)
            log_event(AuditEvent.DOWNLOADS_BLOCKED, request=request, message=f"{n} package(s): {reason}",
                      packages=list(selected.values_list("name", flat=True)[:200]))
            messages.success(request, ngettext("Downloads blocked for %(n)d package.", "Downloads blocked for %(n)d packages.", n) % {"n": n})
        elif action == "unblock":
            selected.update(download_blocked=False, blocked_reason="")
            log_event(AuditEvent.DOWNLOADS_UNBLOCKED, request=request, message=f"{n} package(s)",
                      packages=list(selected.values_list("name", flat=True)[:200]))
            messages.success(request, ngettext("Downloads allowed for %(n)d package.", "Downloads allowed for %(n)d packages.", n) % {"n": n})
        elif action == "delete":
            for p in selected:
                log_event(AuditEvent.PACKAGE_DELETED, request=request, package=p, message="Deleted by admin")
                for f in PackageFile.objects.filter(version__package=p):
                    f.delete()
                p.delete()
            messages.success(request, ngettext("%(n)d package deleted.", "%(n)d packages deleted.", n) % {"n": n})
        return redirect(request.get_full_path())

    qs = _filtered_packages(request.GET)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(request, "console/packages.html", {
        "page": page, "site": site, "repositories": Repository.objects.all(),
        "q": request.GET.get("q", ""), "repo": request.GET.get("repo", ""),
        "blocked": request.GET.get("blocked", ""), "owner": request.GET.get("owner", ""),
        "pending": request.GET.get("pending", ""), "total": qs.count(),
        "blocked_count": Package.objects.filter(download_blocked=True).count(),
    })


def _filtered_packages(params):
    qs = (Package.objects.select_related("repository")
          .annotate(version_count=Count("versions", distinct=True), size=Sum("versions__files__size")))
    q = params.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(summary__icontains=q))
    if params.get("repo"):
        qs = qs.filter(repository__slug=params["repo"])
    if params.get("blocked") == "1":
        qs = qs.filter(download_blocked=True)
    elif params.get("blocked") == "0":
        qs = qs.filter(download_blocked=False)
    owner = params.get("owner", "").strip()
    if owner:
        # subqueries, not joins: joins would multiply the size / version sums
        qs = qs.filter(pk__in=Package.objects.filter(Q(maintainers__user__username__iexact=owner)
                                                     | Q(versions__uploaded_by__username__iexact=owner)).values("pk"))
    if params.get("pending") == "1":
        qs = qs.filter(pk__in=PackageVersion.objects.filter(approved=False).values("package_id"))
    return qs.prefetch_related("maintainers__user").order_by("normalized_name")


# --------------------------------------------------------------------------- repositories / storage


@staff_required
def repositories(request):
    repos = Repository.objects.annotate(package_count=Count("packages", distinct=True))
    rows = []
    for r in repos:
        used = r.storage_used()
        rows.append({"repo": r, "used": used,
                     "pct": round(used * 100 / (r.quota_mb * 1024 * 1024)) if r.quota_mb else None})
    return render(request, "console/repositories.html", {"rows": rows})


@staff_required
def repository_edit(request, pk=None):
    repo = get_object_or_404(Repository, pk=pk) if pk else None
    form = RepositoryForm(request.POST or None, instance=repo)
    if repo is not None:
        form.fields["ecosystem"].disabled = True
    member_form = MemberForm()
    if request.method == "POST":
        if request.POST.get("action") == "add_member" and repo:
            member_form = MemberForm(request.POST)
            if member_form.is_valid():
                user = User.objects.filter(username__iexact=member_form.cleaned_data["username"]).first()
                if user is None:
                    messages.error(request, _("User not found."))
                else:
                    RepositoryMember.objects.update_or_create(repository=repo, user=user,
                                                              defaults={"role": member_form.cleaned_data["role"]})
                    log_event(AuditEvent.REPOSITORY_CHANGED, request=request, repository=repo, target_user=user,
                              message=f"Member {user.username}: {member_form.cleaned_data['role']}")
                    messages.success(request, _("%(user)s added.") % {"user": user.username})
                return redirect("console:repository_edit", pk=repo.pk)
        elif request.POST.get("action") == "remove_member" and repo:
            m = get_object_or_404(RepositoryMember, pk=request.POST.get("member_id"), repository=repo)
            log_event(AuditEvent.REPOSITORY_CHANGED, request=request, repository=repo, target_user=m.user,
                      message=f"Member {m.user.username} removed")
            m.delete()
            return redirect("console:repository_edit", pk=repo.pk)
        elif request.POST.get("action") == "delete" and repo:
            if repo.packages.exists():
                messages.error(request, _("Delete or move the repository's packages first."))
                return redirect("console:repository_edit", pk=repo.pk)
            log_event(AuditEvent.REPOSITORY_CHANGED, request=request, message=f"Repository {repo.slug} deleted")
            repo.delete()
            return redirect("console:repositories")
        elif form.is_valid():
            repo = form.save()
            log_event(AuditEvent.REPOSITORY_CHANGED, request=request, repository=repo,
                      message=f"Repository {repo.slug} saved", changed=form.changed_data)
            messages.success(request, _("Repository %(slug)s saved.") % {"slug": repo.slug})
            return redirect("console:repository_edit", pk=repo.pk)
    return render(request, "console/repository_edit.html", {
        "form": form, "repo": repo, "member_form": member_form,
        "members": repo.members.select_related("user") if repo else [],
    })


@staff_required
def storage(request):
    total = PackageFile.objects.aggregate(s=Sum("size"), n=Count("id"))
    by_repo = (PackageFile.objects.values("repository__slug", "repository__ecosystem")
               .annotate(s=Sum("size"), n=Count("id")).order_by("-s"))
    largest_pkgs = (Package.objects.select_related("repository")
                    .annotate(s=Sum("versions__files__size"), n=Count("versions__files"))
                    .filter(s__isnull=False).order_by("-s")[:25])
    largest_files = PackageFile.objects.select_related("version__package__repository").order_by("-size")[:25]
    by_type = PackageFile.objects.values("packagetype").annotate(s=Sum("size"), n=Count("id")).order_by("-s")
    return render(request, "console/storage.html", {
        "total": total, "by_repo": by_repo, "largest_pkgs": largest_pkgs, "largest_files": largest_files,
        "by_type": by_type,
    })


# --------------------------------------------------------------------------- audit


def _filtered_audit(params):
    qs = AuditEvent.objects.select_related("package__repository", "target_user")
    if params.get("category"):
        qs = qs.filter(category=params["category"])
    if params.get("action"):
        qs = qs.filter(action=params["action"])
    if params.get("user"):
        qs = qs.filter(actor_name__icontains=params["user"])
    if params.get("ip"):
        qs = qs.filter(ip=params["ip"].strip()) if params["ip"].count(".") == 3 or ":" in params["ip"] \
            else qs.filter(ip__startswith=params["ip"].strip())
    if params.get("package"):
        qs = qs.filter(package_name__icontains=params["package"])
    if params.get("success") in ("0", "1"):
        qs = qs.filter(success=params["success"] == "1")
    start = parse_date(params.get("from") or "")
    end = parse_date(params.get("to") or "")
    # Datetime ranges instead of __date lookups: no database-side time-zone conversion needed.
    if start:
        qs = qs.filter(created_at__gte=timezone.make_aware(datetime.combine(start, time.min)))
    if end:
        qs = qs.filter(created_at__lt=timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min)))
    return qs


@staff_required
def audit(request):
    qs = _filtered_audit(request.GET)
    page = Paginator(qs, 100).get_page(request.GET.get("page"))
    actions = sorted({a for acts in AuditEvent.CATEGORIES.values() for a in acts})
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "console/audit.html", {
        "page": page, "f": request.GET, "actions": actions, "categories": list(AuditEvent.CATEGORIES.keys()),
        "querystring": params.urlencode(),
    })


class _Echo:
    def write(self, value):
        return value


@staff_required
def audit_export(request):
    qs = _filtered_audit(request.GET).order_by("-created_at")[:200000]
    writer = csv.writer(_Echo())

    def rows():
        yield writer.writerow(["time", "category", "action", "success", "user", "ip", "via_token", "repository",
                               "package", "version", "filename", "target_user", "message", "user_agent"])
        for e in qs.iterator(chunk_size=2000):
            yield writer.writerow([e.created_at.isoformat(), e.category, e.action, e.success, e.actor_name, e.ip,
                                   e.via_token, e.package.repository.slug if e.package else "", e.package_name,
                                   e.version, e.filename, e.target_user.username if e.target_user else "",
                                   e.message, e.user_agent])

    resp = StreamingHttpResponse(rows(), content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="audit-{timezone.now():%Y%m%d-%H%M}.csv"'
    return resp


# --------------------------------------------------------------------------- import


@staff_required
def import_packages(request):
    upload_form = ImportUploadForm(prefix="file")
    if request.method == "POST":
        upload_form = ImportUploadForm(request.POST, prefix="file")
        files = request.FILES.getlist("files")
        # The page's script sends many files in batches: each batch is one request, all batches add to one job
        # (the first creates it, the others pass its id) and the last one finishes it.
        batched = request.headers.get("X-Upload-Batch") == "1"
        if upload_form.is_valid() and files:
            repo = upload_form.cleaned_data["repository"]
            names = "\n".join(f.name for f in files)
            if batched and request.POST.get("job"):
                job = get_object_or_404(ImportJob, pk=request.POST["job"], source=ImportJob.SOURCE_UPLOAD,
                                        created_by=request.user, status=ImportJob.STATUS_RUNNING, repository=repo)
                job.query = (job.query + "\n" + names)[:200000]
            else:
                total = request.POST.get("total", "")
                job = ImportJob.objects.create(source=ImportJob.SOURCE_UPLOAD, repository=repo, query=names,
                                               created_by=request.user,
                                               total=int(total) if total.isdigit() else len(files))
            final = not batched or request.POST.get("last") == "1"
            importers.run_upload_import(job, files, request.user, request, final=final)
            if batched:
                return JsonResponse({"job": job.pk, "url": reverse("console:import_job", args=[job.pk]),
                                     "imported": job.imported, "skipped": job.skipped, "failed": job.failed,
                                     "done": job.done, "status": job.status})
            _report(request, job)
            return redirect("console:import_job", pk=job.pk)
        if batched:
            return JsonResponse({"error": _("Choose a repository and at least one file.")}, status=400)
        messages.error(request, _("Choose a repository and at least one file."))
    jobs = ImportJob.objects.select_related("repository", "created_by")[:30]
    return render(request, "console/import.html", {"upload_form": upload_form, "jobs": jobs})


@staff_required
def import_folder(request):
    """Import package files that were copied into the server's import folder, straight from disk."""
    root = importers.import_root()
    form = ImportFolderForm(request.POST or None)
    if request.method == "POST":
        if form.is_valid():
            # the page's script sends the ticked items as one newline-separated field ("files_list"), so a
            # selection of thousands is one form field instead of thousands
            selected = request.POST.getlist("files") + [
                line.strip() for line in request.POST.get("files_list", "").splitlines() if line.strip()]
            if request.POST.get("all"):
                selected = [f.relpath for f in importers.scan_import_dir(root)[0]]
            if not selected:
                messages.error(request, _("Select at least one file."))
            else:
                jobs, unrouted = importers.start_folder_import(
                    selected, form.cleaned_data["python_repository"], form.cleaned_data["node_repository"],
                    request.user, after=form.cleaned_data["after"], request=request)
                if unrouted:
                    messages.warning(request, ngettext("%(n)d item not imported: choose a target repository for its type.",
                                                      "%(n)d items not imported: choose a target repository for their type.",
                                                      len(unrouted)) % {"n": len(unrouted)})
                for job in jobs:
                    job.refresh_from_db()
                    if job.is_running:
                        messages.info(request, ngettext("Import job #%(id)d started (%(n)d item for %(repo)s).",
                                                        "Import job #%(id)d started (%(n)d items for %(repo)s).",
                                                        job.total) % {"id": job.pk, "n": job.total,
                                                                      "repo": job.repository.slug})
                    else:
                        _report(request, job)
                if len(jobs) == 1:
                    return redirect("console:import_job", pk=jobs[0].pk)
                return redirect("console:import_folder")
    py_repo = form.cleaned_data.get("python_repository") if form.is_bound and form.is_valid() else \
        form.fields["python_repository"].initial
    npm_repo = form.cleaned_data.get("node_repository") if form.is_bound and form.is_valid() else \
        form.fields["node_repository"].initial
    files, truncated = importers.scan_import_dir(root, py_repo, npm_repo)
    return render(request, "console/import_folder.html", {
        "form": form, "files": files, "truncated": truncated, "root": root,
        "exists": os.path.isdir(root), "new_count": sum(1 for f in files if not f.present),
        "jobs": ImportJob.objects.filter(source=ImportJob.SOURCE_FOLDER).select_related("repository")[:10],
    })


def _report(request, job):
    level = messages.SUCCESS if job.status == ImportJob.STATUS_DONE else messages.WARNING
    messages.add_message(request, level, _("Import finished: %(imported)d imported, %(skipped)d skipped, %(failed)d failed.") % {
        "imported": job.imported, "skipped": job.skipped, "failed": job.failed})


@staff_required
def import_job(request, pk):
    return render(request, "console/import_job.html", {"job": get_object_or_404(ImportJob, pk=pk)})


LOG_TAIL_LINES = 300


@staff_required
def import_job_status(request, pk):
    """Progress of an import job, polled by the job page and the import folder page while it runs."""
    job = get_object_or_404(ImportJob, pk=pk)
    lines = job.log.splitlines()
    return JsonResponse({
        "id": job.pk, "status": job.status, "status_label": str(job.status_label), "running": job.is_running, "stalled": job.is_stalled,
        "total": job.total, "done": job.done, "percent": job.percent, "imported": job.imported,
        "skipped": job.skipped, "failed": job.failed, "current": job.current,
        "log": "\n".join(lines[-LOG_TAIL_LINES:]), "log_truncated": len(lines) > LOG_TAIL_LINES,
    })


# --------------------------------------------------------------------------- approvals


@staff_required
def approvals(request):
    """Uploads by users that wait for administrator approval (Settings -> Upload approval)."""
    if request.method == "POST":
        action = request.POST.get("action")
        ids = request.POST.getlist("ids")
        pending = PackageVersion.objects.filter(approved=False, pk__in=ids).select_related("package")
        reason = request.POST.get("reason", "").strip()[:255]
        n = 0
        for v in pending:
            n += 1
            if action == "approve":
                v.approved = True
                v.save(update_fields=["approved"])
                _refresh_package_fields(v)
                log_event(AuditEvent.VERSION_APPROVED, request=request, package=v.package, version=v.version,
                          target_user=v.uploaded_by)
            elif action == "reject":
                log_event(AuditEvent.VERSION_REJECTED, request=request, package=v.package, version=v.version,
                          target_user=v.uploaded_by, message=reason)
                package = v.package
                for f in v.files.all():
                    f.delete()
                v.delete()
                if not package.versions.exists():
                    package.delete()
        if n:
            messages.success(request, (ngettext("%(n)d upload approved.", "%(n)d uploads approved.", n) if action == "approve"
                              else ngettext("%(n)d upload rejected.", "%(n)d uploads rejected.", n)) % {"n": n})
        else:
            messages.error(request, _("Select at least one upload."))
        return redirect("console:approvals")
    pending = list(PackageVersion.objects.filter(approved=False)
                   .select_related("package__repository", "uploaded_by")
                   .prefetch_related("files", "package__maintainers")
                   .order_by("created_at"))
    for v in pending:
        # uploaded by someone who is not a maintainer (a new version of another user's package, from the browser)
        maintainers = {m.user_id for m in v.package.maintainers.all()}
        v.not_maintainer = v.uploaded_by_id is not None and v.uploaded_by_id not in maintainers
    return render(request, "console/approvals.html", {"pending": pending, "site": SiteSettings.get()})


def _refresh_package_fields(version):
    """After approval, let the package page show the newest approved release's summary."""
    package = version.package
    latest = package.latest_version()
    if latest is not None and latest.pk == version.pk and version.summary:
        package.summary = version.summary
        package.save(update_fields=["summary", "updated_at"])


# --------------------------------------------------------------------------- settings


@staff_required
def site_settings(request):
    site = SiteSettings.get()
    site = SiteSettings.objects.get(pk=site.pk)
    form = SiteSettingsForm(request.POST or None, instance=site)
    if request.method == "POST" and form.is_valid():
        form.save()
        log_event(AuditEvent.SETTINGS_CHANGED, request=request, message=", ".join(form.changed_data),
                  changed=form.changed_data)
        translation.activate(form.instance.language)   # in the language just chosen
        messages.success(request, _("Settings saved."))
        return redirect("console:settings")
    return render(request, "console/settings.html", {"form": form})


def health(request):
    return HttpResponse("ok", content_type="text/plain")


class FAQForm(forms.ModelForm):
    class Meta:
        model = FAQ
        fields = ("section", "question", "answer", "order", "is_published")
        widgets = {"answer": forms.Textarea(attrs={"rows": 12, "data-markdown": "1"})}


@staff_required
def faq_list(request):
    if request.method == "POST" and request.POST.get("action") == "restore_defaults":
        from core.faq_defaults import DEFAULT_FAQ
        existing = set(FAQ.objects.values_list("question", flat=True))
        start = (FAQ.objects.aggregate(m=Max("order"))["m"] or 0) + 10
        added = [FAQ(section=s, question=q, answer=a.strip(), order=start + i * 10)
                 for i, (s, q, a) in enumerate(x for x in DEFAULT_FAQ if x[1] not in existing)]
        FAQ.objects.bulk_create(added)
        log_event(AuditEvent.SETTINGS_CHANGED, request=request, message=f"FAQ: restored {len(added)} default questions")
        messages.success(request, ngettext("Restored %(n)d default question.", "Restored %(n)d default questions.", len(added)) % {
                             "n": len(added)} if added else _("All default questions are already there."))
        return redirect("console:faq")
    from core.views import faq_sections, translated_default
    entries = list(FAQ.objects.all())
    for e in entries:
        e.question_label = translated_default(e.question)   # as the FAQ page shows it
    return render(request, "console/faq.html", {"sections": faq_sections(entries)})


@staff_required
def faq_edit(request, pk=None):
    entry = get_object_or_404(FAQ, pk=pk) if pk else None
    if request.method == "POST" and request.POST.get("action") == "delete" and entry:
        log_event(AuditEvent.SETTINGS_CHANGED, request=request, message=f"FAQ deleted: {entry.question}"[:255])
        entry.delete()
        messages.success(request, _("Question deleted."))
        return redirect("console:faq")
    initial = {}
    if entry is None:
        initial["order"] = (FAQ.objects.aggregate(m=Max("order"))["m"] or 0) + 10
    form = FAQForm(request.POST or None, instance=entry, initial=initial)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        log_event(AuditEvent.SETTINGS_CHANGED, request=request,
                  message=f"FAQ {'updated' if entry else 'added'}: {saved.question}"[:255])
        messages.success(request, _("Question saved."))
        return redirect("console:faq")
    from core.faq_defaults import DEFAULT_FAQ
    is_default = entry is not None and any(entry.question == q and entry.answer.replace("\r\n", "\n").strip() == a.strip()
                                           for _sec, q, a in DEFAULT_FAQ)
    return render(request, "console/faq_edit.html", {"form": form, "entry": entry, "is_default": is_default})


DOWNLOAD_PERIODS = [("1", gettext_lazy("Today")), ("7", gettext_lazy("Last 7 days")),
                    ("30", gettext_lazy("Last 30 days")), ("90", gettext_lazy("Last 90 days")),
                    ("365", gettext_lazy("Last 12 months")), ("all", gettext_lazy("All time"))]


def user_download_totals(user):
    """Today / last 30 days / all time for one user, from the permanent per-day counters."""
    today = timezone.localdate()
    days = user.download_days.all()
    total = days.aggregate(n=Sum("downloads"), b=Sum("bytes"), k=Sum("via_api_key"), last=Max("day"))
    return {"today": days.filter(day=today).aggregate(n=Sum("downloads"))["n"] or 0,
            "d30": days.filter(day__gte=today - timedelta(days=29)).aggregate(n=Sum("downloads"))["n"] or 0,
            "total": total["n"] or 0, "bytes": total["b"] or 0, "via_api_key": total["k"] or 0,
            "last_day": total["last"]}


def _user_download_rows(period, q=""):
    rows = UserDownloadDay.objects.all()
    start = None
    if period != "all":
        start = timezone.localdate() - timedelta(days=int(period) - 1)
        rows = rows.filter(day__gte=start)
    if q:
        rows = rows.filter(Q(user__username__icontains=q) | Q(user__name__icontains=q))
    rows = (rows.values("user").annotate(downloads=Sum("downloads"), bytes=Sum("bytes"),
                                         via_api_key=Sum("via_api_key"), last_day=Max("day"))
            .order_by("-downloads", "user"))
    return rows, start


@staff_required
def user_downloads(request):
    period = request.GET.get("period", "30")
    if period not in dict(DOWNLOAD_PERIODS):
        period = "30"
    q = request.GET.get("q", "").strip()
    rows, start = _user_download_rows(period, q)
    if request.GET.get("format") == "csv":
        rows = list(rows)
        users = {u.pk: u for u in User.objects.filter(pk__in=[r["user"] for r in rows])}
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="user-downloads-{period}.csv"'
        writer = csv.writer(response)
        writer.writerow(["username", "downloads", "with_api_key", "bytes", "last_download_day"])
        for r in rows:
            writer.writerow([users[r["user"]].username, r["downloads"], r["via_api_key"], r["bytes"], r["last_day"]])
        return response
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    users = {u.pk: u for u in User.objects.filter(pk__in=[r["user"] for r in page])}
    for r in page:
        r["u"] = users.get(r["user"])
        r["key_pct"] = round(r["via_api_key"] * 100 / r["downloads"]) if r["downloads"] else 0
    # Downloads that can't be counted for anyone: no API key and not logged in. The audit log still has them
    # while its download events are kept (see prune_audit).
    anon = _downloads().filter(actor__isnull=True)
    if start is not None:
        anon = anon.filter(created_at__gte=timezone.make_aware(datetime.combine(start, time.min)))
    return render(request, "console/user_downloads.html", {
        "page": page, "period": period, "periods": DOWNLOAD_PERIODS, "q": q,
        "anonymous": anon.count(), "key_required": SiteSettings.get().require_api_key,
    })


# --------------------------------------------------------------------------- missing dependencies


def _fetch_commands(rows):
    """hub_import.py fetch commands for the missing packages, per ecosystem (at most 40 names a line)."""
    out = []
    for eco, tool in ((PYTHON, "pypi"), (NODE, "npm")):
        specs = [r.fetch_spec for r in rows if r.repository.ecosystem == eco]
        for i in range(0, len(specs), 40):
            quoted = " ".join(f'"{s}"' for s in specs[i:i + 40])
            out.append(f"python hub_import.py fetch {tool} {quoted} --deps -o bundle/")
    return out


@staff_required
def missing(request):
    """Dependencies that hosted packages declare but the hub can't provide, platform builds, and packages that
    pip / npm asked for and didn't find."""
    if request.method == "POST" and request.POST.get("action") == "clear_requests":
        n, _by_model = MissingRequest.objects.all().delete()
        log_event(AuditEvent.SETTINGS_CHANGED, request=request, message=f"Cleared {n} recorded missing-package requests")
        messages.success(request, _("The list of requested packages was cleared."))
        return redirect("console:missing")
    repos = list(Repository.objects.order_by("ecosystem", "slug"))
    slug = request.GET.get("repo", "")
    chosen = [r for r in repos if r.slug == slug] or repos
    kinds = [Dependency.KIND_RUNTIME]
    if request.GET.get("optional"):
        kinds.append(Dependency.KIND_OPTIONAL)
    if request.GET.get("peer"):
        kinds.append(Dependency.KIND_PEER)
    all_versions = request.GET.get("scope") == "all"
    rows = missing_report.report(chosen, kinds=kinds, all_versions=all_versions)
    fmt = request.GET.get("format")
    if fmt == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="missing-dependencies-{timezone.now():%Y%m%d}.csv"'
        writer = csv.writer(resp)
        writer.writerow(["repository", "package", "status", "required", "hosted_versions", "kinds", "platform",
                         "needed_by"])
        for r in rows:
            writer.writerow([r.repository.slug, r.name, r.status, " | ".join(r.specifiers),
                             " ".join(r.hosted_versions), " ".join(sorted(r.kinds)), r.platform,
                             " ".join(sorted({f"{n.package}@{n.version}" for n in r.needs}))])
        return resp
    if fmt == "fetch":
        return HttpResponse("\n".join(_fetch_commands(rows)) + "\n", content_type="text/plain; charset=utf-8")
    requested = missing_report.requested_not_hosted(chosen)
    return render(request, "console/missing.html", {
        "repos": repos, "repo": slug, "rows": rows, "optional": bool(request.GET.get("optional")),
        "peer": bool(request.GET.get("peer")), "scope": "all" if all_versions else "latest",
        "absent": sum(1 for r in rows if r.status == missing_report.ABSENT),
        "no_match": sum(1 for r in rows if r.status == missing_report.NO_MATCH),
        "conditional": sum(1 for r in rows if r.conditional),
        "platforms": missing_report.platform_builds(chosen, all_versions=all_versions),
        "platform_columns": missing_report.COMMON_PLATFORMS,
        "requested": requested[:300], "requested_total": len(requested),
        "fetch_commands": _fetch_commands(rows), "querystring": request.GET.urlencode(),
    })
