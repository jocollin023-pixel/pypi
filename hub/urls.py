from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("account/tokens/", include("tokens.urls")),
    path("forum/", include("forum.urls")),
    path("manage/", include("console.urls")),
    # Registry protocol endpoints: /python/<repo>/ (pip / twine) and /node/<repo>/ (npm)
    path("python/", include("registry.pypi_urls")),
    path("node/", include("registry.npm_urls")),
    # Old addresses, kept so existing pip / npm configurations keep working
    path("pypi/", include("registry.pypi_urls", namespace="pypi-old")),
    path("npm/", include("registry.npm_urls", namespace="npm-old")),
    # Web UI for packages
    path("", include("registry.urls")),
    path("", include("core.urls")),
]

handler403 = "core.views.error_403"
handler404 = "core.views.error_404"
