from django.urls import path, re_path

from . import views

app_name = "registry"

PKG = r"(?P<repo>[-a-zA-Z0-9_]+)/(?P<name>(?:@[^/]+/)?[^/@][^/]*)"

urlpatterns = [
    path("packages/", views.package_list, name="package_list"),
    path("packages/python/", views.package_list, {"ecosystem": "python"}, name="python_packages"),
    path("packages/node/", views.package_list, {"ecosystem": "node"}, name="node_packages"),
    path("upload/", views.upload_page, name="upload"),
    path("download/<int:file_id>/", views.web_download, name="download"),
    re_path(rf"^p/{PKG}/manage/$", views.package_manage, name="package_manage"),
    re_path(rf"^p/{PKG}/manage/action/$", views.package_action, name="package_action"),
    re_path(rf"^p/{PKG}/v/(?P<version>[^/]+)/$", views.package_detail, name="version_detail"),
    re_path(rf"^p/{PKG}/$", views.package_detail, name="package_detail"),
]
