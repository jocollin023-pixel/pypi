from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("account/tokens/", include("tokens.urls")),
    path("forum/", include("forum.urls")),
    path("manage/", include("console.urls")),
    # Registry protocol endpoints (pip / twine / npm)
    path("pypi/", include("registry.pypi_urls")),
    path("npm/", include("registry.npm_urls")),
    # Web UI for packages
    path("", include("registry.urls")),
    path("", include("core.urls")),
]

handler403 = "core.views.error_403"
handler404 = "core.views.error_404"
