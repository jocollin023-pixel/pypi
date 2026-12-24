from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.home, name="home"),
    path("docs/", views.docs, name="docs"),
    path("faq/", views.faq, name="faq"),
    path("api/v1/whoami/", views.api_whoami, name="api_whoami"),
    path("api/v1/repositories/", views.api_repositories, name="api_repositories"),
]
