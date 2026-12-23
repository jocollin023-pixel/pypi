from .models import SiteSettings, TrafficAlert


def site(request):
    ctx = {"site": SiteSettings.get()}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        ctx["open_alert_count"] = TrafficAlert.objects.filter(acknowledged=False).count()
    return ctx
