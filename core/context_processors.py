from .models import SiteSettings, TrafficAlert


def site(request):
    from registry import filetypes
    ctx = {"site": SiteSettings.get(),
           "file_types": {"accept": filetypes.ACCEPT_ATTR, "python": filetypes.PYTHON_EXT_TEXT,
                          "node": filetypes.NODE_EXT_TEXT}}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        ctx["open_alert_count"] = TrafficAlert.objects.filter(acknowledged=False).count()
        from registry.models import PackageVersion
        ctx["pending_upload_count"] = PackageVersion.objects.filter(approved=False).count()
    return ctx
