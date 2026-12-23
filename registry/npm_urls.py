from django.urls import path, re_path

from . import npm_views as v

app_name = "npm"

REPO = r"(?P<repo>[-a-zA-Z0-9_]+)"
NAME = r"(?P<name>(?:@[^/]+/)?[^/@\-][^/]*)"

urlpatterns = [
    re_path(rf"^{REPO}/$", v.root, name="root"),
    re_path(rf"^{REPO}/-/ping$", v.ping, name="ping"),
    re_path(rf"^{REPO}/-/whoami$", v.whoami, name="whoami"),
    re_path(rf"^{REPO}/-/user/org\.couchdb\.user:(?P<username>[^/]+)$", v.login, name="login"),
    re_path(rf"^{REPO}/-/v1/search$", v.search, name="search"),
    re_path(rf"^{REPO}/-/npm/v1/security/.*$", v.audit_stub, name="audit"),
    re_path(rf"^{REPO}/{NAME}/-/(?P<filename>[^/]+\.tgz)$", v.tarball, name="tarball"),
    re_path(rf"^{REPO}/{NAME}/-rev/(?P<rev>[^/]+)$", v.package_revision, name="revision"),
    re_path(rf"^{REPO}/{NAME}/(?P<version>[^/\-][^/]*)$", v.version_document, name="version"),
    re_path(rf"^{REPO}/{NAME}$", v.package_document, name="package"),
]
