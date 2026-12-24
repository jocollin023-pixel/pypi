import base64
import hashlib
import io
import json
import tarfile
import tempfile
import zipfile

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from accounts.models import User
from audit.models import AuditEvent
from core.models import BlockedIP, SiteSettings, TrafficAlert
from forum.models import Category, Topic
from registry.models import Package, PackageFile, PackageMaintainer, PackageVersion, Repository, RepositoryMember
from tokens.models import APIToken

TMP_MEDIA = tempfile.mkdtemp(prefix="hub-test-media-")


def make_wheel(name="demo_pkg", version="1.0.0", requires=("requests>=2.0", 'pytest; extra == "test"')):
    buf = io.BytesIO()
    meta = [f"Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}", "Summary: A demo package",
            "License: MIT", "Requires-Python: >=3.8"] + [f"Requires-Dist: {r}" for r in requires]
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{name}/__init__.py", "")
        zf.writestr(f"{name}-{version}.dist-info/METADATA", "\n".join(meta) + "\n\nLong description here.\n")
    return f"{name}-{version}-py3-none-any.whl", buf.getvalue()


def make_sdist(name="demo-pkg", version="1.0.0"):
    buf = io.BytesIO()
    pkginfo = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nSummary: sdist demo\n".encode()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(f"{name}-{version}/PKG-INFO")
        info.size = len(pkginfo)
        tf.addfile(info, io.BytesIO(pkginfo))
    return f"{name}-{version}.tar.gz", buf.getvalue()


def make_tagged_wheel(name="annotated-doc", version="0.0.4", tags=("py3-none-any",)):
    """Wheel with METADATA and a WHEEL file listing its tags."""
    buf = io.BytesIO()
    dist = f"{name.replace('-', '_')}-{version}.dist-info"
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{name.replace('-', '_')}/__init__.py", "")
        zf.writestr(f"{dist}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n\n")
        zf.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
                    + "".join(f"Tag: {t}\n" for t in tags))
    return buf.getvalue()


def make_npm_tgz(name="left-pad-demo", version="1.0.0", deps=None):
    manifest = {"name": name, "version": version, "description": "npm demo", "license": "MIT",
                "dependencies": deps or {"lodash": "^4.17.0"}}
    data = json.dumps(manifest).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    return manifest, buf.getvalue()


def make_sdist_format(name, version, fmt, extra=None):
    """Python sdist in another archive format: 'zip', 'bz2', 'xz' or 'tgz'."""
    pkginfo = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nSummary: {fmt} sdist\n".encode()
    members = {f"{name}-{version}/PKG-INFO": pkginfo, **(extra or {})}
    buf = io.BytesIO()
    if fmt == "zip":
        with zipfile.ZipFile(buf, "w") as zf:
            for n, d in members.items():
                zf.writestr(n, d)
        return f"{name}-{version}.zip", buf.getvalue()
    mode = {"bz2": "w:bz2", "xz": "w:xz", "tgz": "w:gz"}[fmt]
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for n, d in members.items():
            info = tarfile.TarInfo(n)
            info.size = len(d)
            tf.addfile(info, io.BytesIO(d))
    ext = {"bz2": ".tar.bz2", "xz": ".tar.xz", "tgz": ".tgz"}[fmt]
    return f"{name}-{version}{ext}", buf.getvalue()


def npm_publish_body(manifest, tgz):
    name, version = manifest["name"], manifest["version"]
    return {
        "_id": name, "name": name, "dist-tags": {"latest": version},
        "versions": {version: {**manifest, "dist": {"shasum": hashlib.sha1(tgz).hexdigest(),
                                                    "integrity": "sha512-" + base64.b64encode(hashlib.sha512(tgz).digest()).decode()}}},
        "_attachments": {f"{name}-{version}.tgz": {"content_type": "application/octet-stream",
                                                   "data": base64.b64encode(tgz).decode(), "length": len(tgz)}},
    }


def basic(token):
    return "Basic " + base64.b64encode(f"__token__:{token}".encode()).decode()


@override_settings(MEDIA_ROOT=TMP_MEDIA, IMPORT_BACKGROUND=False)
class HubTestCase(TestCase):
    def setUp(self):
        cache.clear()  # site settings / IP blocklist are cached; DB rollbacks don't invalidate them
        self.admin = User.objects.create_superuser("admin", "admin-pass-123", name="Admin", phone="+15550100000")
        self.alice = User.objects.create_user("alice", "alice-pass-123", name="Alice Smith", phone="+15550100001")
        self.bob = User.objects.create_user("bob", "bob-pass-123", name="Bob Jones", phone="+15550100002")
        self.pypi = Repository.objects.get(slug="pypi")
        self.npm = Repository.objects.get(slug="npm")
        _, self.alice_publish = APIToken.issue(self.alice, "publish", scope=APIToken.SCOPE_PUBLISH)
        _, self.alice_read = APIToken.issue(self.alice, "read", scope=APIToken.SCOPE_READ)
        _, self.bob_publish = APIToken.issue(self.bob, "publish", scope=APIToken.SCOPE_PUBLISH)

    def twine_upload(self, token, filename, data, repo="pypi", **fields):
        return self.client.post(
            f"/python/{repo}/legacy/",
            {":action": "file_upload", "protocol_version": "1", **fields,
             "content": SimpleUploadedFile(filename, data)},
            HTTP_AUTHORIZATION=basic(token),
        )

    def npm_publish(self, token, manifest, tgz, repo="npm"):
        name = manifest["name"].replace("/", "%2f")
        return self.client.put(f"/node/{repo}/{name}", data=json.dumps(npm_publish_body(manifest, tgz)),
                               content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {token}")


class PythonRegistryTests(HubTestCase):
    def test_upload_index_download(self):
        fn, data = make_wheel()
        r = self.twine_upload(self.alice_publish, fn, data, sha256_digest=hashlib.sha256(data).hexdigest())
        self.assertEqual(r.status_code, 200, r.content)
        pkg = Package.objects.get(normalized_name="demo-pkg")
        self.assertTrue(pkg.is_owner(self.alice))
        self.assertEqual(pkg.summary, "A demo package")
        deps = {d.name: d for d in pkg.versions.get().dependencies.all()}
        self.assertEqual(deps["requests"].specifier, ">=2.0")
        self.assertEqual(deps["pytest"].kind, "optional")

        # simple index & name normalisation redirect
        r = self.client.get("/python/pypi/simple/")
        self.assertContains(r, "demo_pkg")
        r = self.client.get("/python/pypi/simple/Demo_Pkg/")
        self.assertEqual(r.status_code, 301)
        r = self.client.get("/python/pypi/simple/demo-pkg/")
        self.assertContains(r, fn)
        self.assertContains(r, "#sha256=" + hashlib.sha256(data).hexdigest())
        self.assertContains(r, 'data-requires-python="&gt;=3.8"')

        r = self.client.get(f"/python/pypi/packages/demo-pkg/{fn}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b"".join(r.streaming_content), data)
        pkg.refresh_from_db()
        self.assertEqual(pkg.download_count, 1)
        self.assertTrue(AuditEvent.objects.filter(action="download", package=pkg).exists())

        # the old /pypi/ address still works, and its links point to the new /python/ address
        r = self.client.get("/pypi/pypi/simple/demo-pkg/")
        self.assertContains(r, f"/python/pypi/packages/demo-pkg/{fn}")
        self.assertEqual(self.client.get(f"/pypi/pypi/packages/demo-pkg/{fn}").status_code, 200)

    def test_sdist_and_duplicate(self):
        fn, data = make_sdist()
        self.assertEqual(self.twine_upload(self.alice_publish, fn, data).status_code, 200)
        r = self.twine_upload(self.alice_publish, fn, data)
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"already exists", r.content)

    def test_permissions(self):
        fn, data = make_wheel()
        # no auth
        r = self.client.post("/python/pypi/legacy/", {"content": SimpleUploadedFile(fn, data)})
        self.assertEqual(r.status_code, 401)
        # read-only token
        self.assertEqual(self.twine_upload(self.alice_read, fn, data).status_code, 403)
        # owner publishes, other user cannot add versions
        self.assertEqual(self.twine_upload(self.alice_publish, fn, data).status_code, 200)
        fn2, data2 = make_wheel(version="1.1.0")
        r = self.twine_upload(self.bob_publish, fn2, data2)
        self.assertEqual(r.status_code, 403)
        self.assertTrue(AuditEvent.objects.filter(action="upload_rejected", actor=self.bob).exists())
        # revoked token
        t = APIToken.objects.get(user=self.alice, name="publish")
        t.revoke()
        self.assertEqual(self.twine_upload(self.alice_publish, fn2, data2).status_code, 401)

    def test_bad_digest_and_bad_file(self):
        fn, data = make_wheel()
        self.assertEqual(self.twine_upload(self.alice_publish, fn, data, sha256_digest="0" * 64).status_code, 400)
        self.assertEqual(self.twine_upload(self.alice_publish, "x-1.0-py3-none-any.whl", b"junk").status_code, 400)
        self.assertEqual(self.twine_upload(self.alice_publish, "evil.exe", b"junk").status_code, 400)

    def test_private_repository(self):
        repo = Repository.objects.create(name="Private", slug="private-py", ecosystem="python", is_private=True,
                                         open_publishing=False)
        fn, data = make_wheel()
        self.assertEqual(self.twine_upload(self.alice_publish, fn, data, repo="private-py").status_code, 403)
        RepositoryMember.objects.create(repository=repo, user=self.alice, role="write")
        self.assertEqual(self.twine_upload(self.alice_publish, fn, data, repo="private-py").status_code, 200)
        self.assertEqual(self.client.get("/python/private-py/simple/").status_code, 401)
        r = self.client.get("/python/private-py/simple/", HTTP_AUTHORIZATION=basic(self.alice_read))
        self.assertEqual(r.status_code, 200)
        r = self.client.get("/python/private-py/simple/", HTTP_AUTHORIZATION=basic(self.bob_publish))
        self.assertEqual(r.status_code, 403)


class NpmRegistryTests(HubTestCase):
    def test_publish_install(self):
        manifest, tgz = make_npm_tgz()
        r = self.npm_publish(self.alice_publish, manifest, tgz)
        self.assertEqual(r.status_code, 201, r.content)
        r = self.client.get("/node/npm/left-pad-demo")
        doc = r.json()
        self.assertEqual(doc["dist-tags"]["latest"], "1.0.0")
        tarball = doc["versions"]["1.0.0"]["dist"]["tarball"]
        self.assertTrue(tarball.endswith("/node/npm/left-pad-demo/-/left-pad-demo-1.0.0.tgz"))
        self.assertEqual(doc["versions"]["1.0.0"]["dist"]["shasum"], hashlib.sha1(tgz).hexdigest())
        r = self.client.get("/node/npm/left-pad-demo/-/left-pad-demo-1.0.0.tgz")
        self.assertEqual(b"".join(r.streaming_content), tgz)
        # republish same version is refused
        self.assertEqual(self.npm_publish(self.alice_publish, manifest, tgz).status_code, 403)
        # version document
        self.assertEqual(self.client.get("/node/npm/left-pad-demo/latest").json()["version"], "1.0.0")
        # the old /npm/ address still works, and its tarball links use the new /node/ address
        old = self.client.get("/npm/npm/left-pad-demo").json()
        self.assertTrue(old["versions"]["1.0.0"]["dist"]["tarball"].endswith("/node/npm/left-pad-demo/-/left-pad-demo-1.0.0.tgz"))

    def test_scoped_package(self):
        manifest, tgz = make_npm_tgz(name="@acme/widget", version="2.0.0-beta.1")
        self.assertEqual(self.npm_publish(self.alice_publish, manifest, tgz).status_code, 201)
        doc = self.client.get("/node/npm/@acme%2fwidget").json()
        self.assertIn("2.0.0-beta.1", doc["versions"])
        url = doc["versions"]["2.0.0-beta.1"]["dist"]["tarball"]
        path = url.split("testserver", 1)[1]
        self.assertEqual(self.client.get(path).status_code, 200)
        # second scope with same basename does not collide
        m2, t2 = make_npm_tgz(name="@other/widget", version="2.0.0-beta.1")
        self.assertEqual(self.npm_publish(self.bob_publish, m2, t2).status_code, 201)

    def test_login_whoami_search(self):
        r = self.client.put("/node/npm/-/user/org.couchdb.user:alice",
                            data=json.dumps({"name": "alice", "password": "alice-pass-123"}),
                            content_type="application/json")
        self.assertEqual(r.status_code, 201)
        token = r.json()["token"]
        r = self.client.get("/node/npm/-/whoami", HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(r.json()["username"], "alice")
        bad = self.client.put("/node/npm/-/user/org.couchdb.user:alice",
                              data=json.dumps({"name": "alice", "password": "nope"}), content_type="application/json")
        self.assertEqual(bad.status_code, 401)
        manifest, tgz = make_npm_tgz()
        self.npm_publish(token, manifest, tgz)
        r = self.client.get("/node/npm/-/v1/search?text=left")
        self.assertEqual(r.json()["total"], 1)


class DownloadControlTests(HubTestCase):
    def setUp(self):
        super().setUp()
        fn, data = make_wheel()
        self.twine_upload(self.alice_publish, fn, data)
        self.url = f"/python/pypi/packages/demo-pkg/{fn}"
        self.pkg = Package.objects.get(normalized_name="demo-pkg")

    def test_package_block(self):
        self.pkg.download_blocked = True
        self.pkg.save()
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 403)
        self.assertTrue(AuditEvent.objects.filter(action="download_denied").exists())

    def test_global_block(self):
        s = SiteSettings.get()
        s.global_download_block = True
        s.save()
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_ip_block_and_user_block(self):
        BlockedIP.objects.create(network="127.0.0.0/8", scope="downloads")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get("/").status_code, 200)  # downloads-only scope
        BlockedIP.objects.all().delete()
        self.bob.download_blocked = True
        self.bob.save()
        self.assertEqual(self.client.get(self.url, HTTP_AUTHORIZATION=basic(self.bob_publish)).status_code, 403)
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_site_wide_ip_block(self):
        BlockedIP.objects.create(network="127.0.0.1", scope="all")
        self.assertEqual(self.client.get("/").status_code, 403)

    def test_access_mode_downloads(self):
        s = SiteSettings.get()
        s.access_mode = SiteSettings.ACCESS_DOWNLOADS
        s.save()
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.assertEqual(self.client.get(self.url, HTTP_AUTHORIZATION=basic(self.alice_read)).status_code, 200)
        self.assertEqual(self.client.get("/python/pypi/simple/demo-pkg/").status_code, 200)  # browsing stays open
        self.assertEqual(self.client.get("/p/pypi/demo-pkg/").status_code, 200)

    def test_access_mode_private(self):
        s = SiteSettings.get()
        s.access_mode = SiteSettings.ACCESS_PRIVATE
        s.save()
        # web pages redirect to login; auth pages stay reachable
        for url in ["/", "/packages/", "/p/pypi/demo-pkg/", "/forum/", "/docs/"]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertTrue(r["Location"].startswith("/accounts/login/"), url)
        for url in ["/accounts/login/", "/accounts/register/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        # registry + API need a token
        self.assertEqual(self.client.get("/python/pypi/simple/").status_code, 401)
        self.assertEqual(self.client.get("/node/npm/anything").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/repositories/").status_code, 401)
        self.assertEqual(self.client.get(self.url).status_code, 401)
        auth = {"HTTP_AUTHORIZATION": basic(self.alice_read)}
        self.assertEqual(self.client.get("/python/pypi/simple/demo-pkg/", **auth).status_code, 200)
        self.assertEqual(self.client.get(self.url, **auth).status_code, 200)
        # logged-in users browse normally
        self.client.login(username="bob", password="bob-pass-123")
        self.assertEqual(self.client.get("/p/pypi/demo-pkg/").status_code, 200)

    def test_offline_unknown_npm_package_is_404(self):
        r = self.client.get("/node/npm/express")
        self.assertEqual(r.status_code, 404)
        self.assertIn("imported", r.json()["error"])

    def test_traffic_alert_and_auto_block(self):
        s = SiteSettings.get()
        s.max_downloads_per_window = 3
        s.auto_block = True
        s.save()
        for _ in range(3):
            self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(TrafficAlert.objects.count(), 1)
        self.assertTrue(BlockedIP.objects.filter(automatic=True).exists())
        self.assertEqual(self.client.get(self.url).status_code, 403)


class AccountTests(HubTestCase):
    def test_register_login_suspend(self):
        r = self.client.post("/accounts/register/", {"username": "carol", "name": "Carol", "phone": "+1 555 010 0003",
                                                     "password1": "Sup3r-secret-pw", "password2": "Sup3r-secret-pw"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(AuditEvent.objects.filter(action="register").exists())
        self.client.logout()
        carol = User.objects.get(username="carol")
        carol.suspend("spam")
        r = self.client.post("/accounts/login/", {"username": "carol", "password": "Sup3r-secret-pw"})
        self.assertContains(r, "suspended")
        # suspended users' tokens stop working
        _, raw = APIToken.issue(carol, "t", scope="publish")
        fn, data = make_wheel()
        self.assertEqual(self.twine_upload(raw, fn, data).status_code, 401)

    def test_failed_login_lockout(self):
        for _ in range(10):
            self.client.post("/accounts/login/", {"username": "alice", "password": "wrong"})
        r = self.client.post("/accounts/login/", {"username": "alice", "password": "alice-pass-123"})
        self.assertContains(r, "Too many failed login attempts")

    def test_no_email_password_reset(self):
        # passwords are reset by an administrator; the email reset pages are gone
        self.assertEqual(self.client.get("/accounts/password-reset/").status_code, 404)
        self.assertContains(self.client.get("/accounts/login/"), "Ask an administrator to reset it")

    def test_token_page(self):
        self.client.login(username="bob", password="bob-pass-123")
        r = self.client.post("/account/tokens/", {"name": "ci", "scope": "read", "expires_days": "30"})
        self.assertContains(r, "phub_")
        token = APIToken.objects.get(user=self.bob, name="ci")
        self.assertIsNotNone(token.expires_at)
        self.client.post(f"/account/tokens/{token.pk}/revoke/")
        token.refresh_from_db()
        self.assertTrue(token.is_revoked)


class WebAndConsoleTests(HubTestCase):
    def setUp(self):
        super().setUp()
        fn, data = make_wheel()
        self.twine_upload(self.alice_publish, fn, data)
        manifest, tgz = make_npm_tgz()
        self.npm_publish(self.alice_publish, manifest, tgz)
        self.client.get(f"/python/pypi/packages/demo-pkg/{fn}")

    def test_public_pages(self):
        for url in ["/", "/packages/", "/packages/python/", "/packages/node/?q=left", "/docs/", "/forum/",
                    "/forum/c/general/", "/p/pypi/demo_pkg/", "/p/pypi/demo-pkg/v/1.0.0/", "/p/npm/left-pad-demo/",
                    "/accounts/u/alice/", "/accounts/login/", "/accounts/register/"]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)

    def test_user_pages_and_manage(self):
        self.client.login(username="alice", password="alice-pass-123")
        for url in ["/accounts/profile/", "/accounts/security/", "/accounts/packages/", "/account/tokens/",
                    "/upload/", "/p/pypi/demo-pkg/manage/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        r = self.client.post("/p/pypi/demo-pkg/manage/action/", {"action": "add_maintainer", "username": "bob"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Package.objects.get(normalized_name="demo-pkg").is_maintainer(self.bob))
        # bob (maintainer) may now publish a new version
        fn2, d2 = make_wheel(version="1.1.0")
        self.assertEqual(self.twine_upload(self.bob_publish, fn2, d2).status_code, 200)
        # web upload of npm tarball
        manifest, tgz = make_npm_tgz(name="web-upload-demo")
        r = self.client.post("/upload/", {"repository": self.npm.pk,
                                          "file": SimpleUploadedFile("web-upload-demo-1.0.0.tgz", tgz)})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Package.objects.filter(name="web-upload-demo").exists())

    def test_forum(self):
        self.client.login(username="bob", password="bob-pass-123")
        r = self.client.post("/forum/c/general/new/", {"title": "Hello", "body": "First post", "package": "demo-pkg"})
        topic = Topic.objects.get(title="Hello")
        self.assertEqual(topic.package.name, "demo_pkg")
        self.client.post(f"/forum/t/{topic.pk}/", {"body": "A reply"})
        topic.refresh_from_db()
        self.assertEqual(topic.reply_count, 1)
        r = self.client.post("/forum/c/announcements/new/", {"title": "x", "body": "y"})
        self.assertFalse(Topic.objects.filter(category=Category.objects.get(slug="announcements")).exists())

    def test_console_requires_staff(self):
        self.client.login(username="alice", password="alice-pass-123")
        self.assertEqual(self.client.get("/manage/").status_code, 403)

    def test_console_pages(self):
        self.client.login(username="admin", password="admin-pass-123")
        for url in ["/manage/", "/manage/traffic/", "/manage/traffic.json", "/manage/ip-blocks/", "/manage/users/",
                    f"/manage/users/{self.alice.pk}/", "/manage/tokens/", "/manage/packages/",
                    "/manage/repositories/", f"/manage/repositories/{self.pypi.pk}/", "/manage/repositories/new/",
                    "/manage/storage/", "/manage/audit/", "/manage/audit/?category=download&ip=127.0.0.1",
                    "/manage/import/", "/manage/settings/"]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
        r = self.client.get("/manage/audit/export.csv")
        self.assertIn(b"download", b"".join(r.streaming_content))

    def test_console_actions(self):
        self.client.login(username="admin", password="admin-pass-123")
        # suspend user + revoke tokens
        self.client.post(f"/manage/users/{self.bob.pk}/action/", {"action": "suspend", "reason": "abuse",
                                                                  "revoke_tokens": "on"})
        self.bob.refresh_from_db()
        self.assertTrue(self.bob.is_suspended)
        self.assertFalse(self.bob.api_tokens.active().exists())
        # issue token for a user
        self.client.post(f"/manage/users/{self.alice.pk}/action/", {"action": "issue_token", "name": "from admin",
                                                                    "scope": "read", "expires_days": "30"})
        t = APIToken.objects.get(name="from admin")
        self.assertEqual(t.created_by, self.admin)
        # block IP
        self.client.post("/manage/ip-blocks/", {"network": "10.1.2.0/24", "scope": "downloads", "reason": "scraper"})
        self.assertTrue(BlockedIP.match("10.1.2.99", downloads=True))
        # bulk block packages
        pkg = Package.objects.get(normalized_name="demo-pkg")
        self.client.post("/manage/packages/", {"action": "block", "ids": [pkg.pk], "reason": "license"})
        pkg.refresh_from_db()
        self.assertTrue(pkg.download_blocked)
        self.client.post("/manage/packages/", {"action": "unblock", "scope": "filtered", "q": "", "repo": "pypi"})
        pkg.refresh_from_db()
        self.assertFalse(pkg.download_blocked)
        # global switch
        self.client.post("/manage/packages/", {"action": "global_block", "message": "maintenance"})
        self.assertTrue(SiteSettings.get().global_download_block)
        # import uploaded files
        fn, data = make_sdist(name="imported-pkg", version="0.1.0")
        r = self.client.post("/manage/import/", {"kind": "upload", "file-repository": self.pypi.pk,
                                                 "files": [SimpleUploadedFile(fn, data)]})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Package.objects.filter(normalized_name="imported-pkg").exists())
        self.assertTrue(AuditEvent.objects.filter(action="import").exists())


class LocalFolderImportTests(HubTestCase):
    def setUp(self):
        super().setUp()
        import os
        self.root = tempfile.mkdtemp(prefix="hub-import-")
        os.makedirs(os.path.join(self.root, "python"))
        os.makedirs(os.path.join(self.root, "npm", "deep"))
        for fn, data in (make_wheel("folder_pkg", "1.0.0", ()), make_sdist("folder-pkg", "1.0.0")):
            path = os.path.join(self.root, "python", fn)
            with open(path, "wb") as fh:
                fh.write(data)
        _, tgz = make_npm_tgz("folder-npm", "2.0.0", deps={})
        with open(os.path.join(self.root, "npm", "deep", "folder-npm-2.0.0.tgz"), "wb") as fh:
            fh.write(tgz)
        with open(os.path.join(self.root, "notes.txt"), "w") as fh:
            fh.write("ignored")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)

    def _exists(self, *parts):
        import os
        return os.path.exists(os.path.join(self.root, *parts))

    def test_scan_lists_package_files(self):
        from registry import importers
        files, truncated = importers.scan_import_dir(self.root, self.pypi, self.npm)
        self.assertFalse(truncated)
        self.assertEqual(sorted(f.relpath for f in files),
                         ["npm/deep/folder-npm-2.0.0.tgz", "python/folder-pkg-1.0.0.tar.gz",
                          "python/folder_pkg-1.0.0-py3-none-any.whl"])
        npm_file = next(f for f in files if f.ecosystem == "node")
        self.assertEqual((npm_file.name, npm_file.version, npm_file.present), ("folder-npm", "2.0.0", False))

    def test_import_routes_by_type_and_moves(self):
        from registry import importers
        rels = [f.relpath for f in importers.scan_import_dir(self.root)[0]]
        jobs, unrouted = importers.import_folder(rels, self.pypi, self.npm, self.admin, after="move", root=self.root)
        self.assertEqual(unrouted, [])
        self.assertEqual(sorted((j.repository.slug, j.imported, j.failed) for j in jobs),
                         [("npm", 1, 0), ("pypi", 2, 0)])
        self.assertEqual(PackageFile.objects.filter(version__package__normalized_name="folder-pkg").count(), 2)
        self.assertTrue(Package.objects.filter(repository=self.npm, name="folder-npm").exists())
        self.assertFalse(self._exists("python", "folder-pkg-1.0.0.tar.gz"))
        self.assertTrue(self._exists("_imported"))
        # moved files are not listed again
        self.assertEqual(importers.scan_import_dir(self.root)[0], [])

    def test_existing_files_are_skipped_and_marked_present(self):
        from registry import importers
        rels = [f.relpath for f in importers.scan_import_dir(self.root)[0]]
        importers.import_folder(rels, self.pypi, self.npm, self.admin, after="keep", root=self.root)
        files, _ = importers.scan_import_dir(self.root, self.pypi, self.npm)
        self.assertTrue(all(f.present for f in files))
        jobs, _ = importers.import_folder(rels, self.pypi, self.npm, self.admin, after="delete", root=self.root)
        self.assertEqual(sum(j.skipped for j in jobs), 3)
        self.assertEqual(importers.scan_import_dir(self.root)[0], [])  # skipped files were deleted too

    def test_path_traversal_rejected(self):
        import os
        from registry import importers
        from registry.models import ImportJob
        outside = os.path.join(os.path.dirname(self.root), "outside-pkg-1.0.0.tar.gz")
        job = ImportJob.objects.create(source=ImportJob.SOURCE_FOLDER, repository=self.pypi)
        importers.run_local_import(job, ["../" + os.path.basename(outside), "python/../../x.whl"], self.admin,
                                   root=self.root)
        self.assertEqual((job.imported, job.failed), (0, 2))
        self.assertIn("not found in the import folder", job.log)

    def test_console_page_and_import(self):
        self.client.force_login(self.admin)
        with self.settings(HUB_IMPORT_DIR=self.root):
            r = self.client.get(reverse("console:import_folder"))
            self.assertContains(r, "folder_pkg-1.0.0-py3-none-any.whl")
            self.assertContains(r, "3 new")
            r = self.client.post(reverse("console:import_folder"), {
                "python_repository": self.pypi.pk, "node_repository": self.npm.pk, "after": "keep",
                "files": ["python/folder_pkg-1.0.0-py3-none-any.whl"]})
            self.assertEqual(r.status_code, 302)
            self.assertTrue(Package.objects.filter(normalized_name="folder-pkg").exists())
            self.assertTrue(self._exists("python", "folder_pkg-1.0.0-py3-none-any.whl"))
            r = self.client.post(reverse("console:import_folder"), {
                "python_repository": self.pypi.pk, "node_repository": "", "after": "keep", "all": "1"})
            self.assertFalse(Package.objects.filter(name="folder-npm").exists())  # no npm repo chosen
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("console:import_folder")).status_code, 403)

    def test_management_command(self):
        from django.core.management import call_command
        out = io.StringIO()
        call_command("import_packages", dir=self.root, list=True, stdout=out)
        self.assertIn("3 found, 3 new", out.getvalue())
        call_command("import_packages", dir=self.root, after="move", stdout=out)
        self.assertEqual(Package.objects.filter(name__in=["folder_pkg", "folder-pkg", "folder-npm"]).count(), 2)
        self.assertFalse(self._exists("npm", "deep", "folder-npm-2.0.0.tgz"))


class FileTypeTests(HubTestCase):
    def test_detect_by_extension_and_content(self):
        from registry import filetypes as ft
        _, sdist = make_sdist("x", "1.0")
        _, npm_tgz = make_npm_tgz("x", "1.0.0")
        self.assertEqual(ft.detect("x-1.0-py3-none-any.whl").kind, ft.WHEEL)
        self.assertEqual(ft.detect("x-1.0.zip").ecosystem, ft.PYTHON)
        self.assertEqual(ft.detect("x-1.0.tar.bz2").kind, ft.SDIST)
        self.assertEqual(ft.detect("x-1.0.tar.gz", io.BytesIO(sdist)).ecosystem, ft.PYTHON)
        self.assertEqual(ft.detect("x-1.0.0.tar.gz", io.BytesIO(npm_tgz)).ecosystem, ft.NODE)
        self.assertEqual(ft.detect("x-1.0.tgz", io.BytesIO(sdist)).ecosystem, ft.PYTHON)
        self.assertEqual(ft.detect("x-1.0.0.tgz", io.BytesIO(npm_tgz)).kind, ft.NPM)
        self.assertEqual(ft.detect("x-1.0.0.tgz").ecosystem, ft.NODE)      # unreadable: extension decides
        self.assertEqual(ft.detect("x-1.0.0.tar.gz").ecosystem, ft.PYTHON)
        self.assertIsNone(ft.detect("x-1.0.exe"))
        # a Python sdist that also ships a package.json is still Python
        _, both = make_sdist_format("y", "1.0", "tgz", {"y-1.0/package.json": b"{}"})
        self.assertEqual(ft.detect("y-1.0.tar.gz", io.BytesIO(both)).ecosystem, ft.PYTHON)

    def test_twine_upload_other_sdist_formats(self):
        for fmt in ("zip", "bz2", "xz"):
            fn, data = make_sdist_format("fmt-demo", "1.0." + str(len(fmt)), fmt)
            r = self.twine_upload(self.alice_publish, fn, data)
            self.assertEqual(r.status_code, 200, (fmt, r.content))
        files = PackageFile.objects.filter(version__package__normalized_name="fmt-demo")
        self.assertEqual(sorted(f.packagetype for f in files), ["sdist"] * 3)
        self.assertContains(self.client.get("/python/pypi/simple/fmt-demo/"), "fmt-demo-1.0.3.zip")
        r = self.client.get(f"/python/pypi/packages/fmt-demo/fmt-demo-1.0.3.zip")
        self.assertEqual(r["Content-Type"], "application/zip")

    def test_npm_tarball_rejected_by_python_repo(self):
        manifest, tgz = make_npm_tgz("wrong-place", "1.0.0")
        r = self.twine_upload(self.alice_publish, "wrong-place-1.0.0.tar.gz", tgz)
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"npm package", r.content)

    def test_web_upload_routes_and_checks_types(self):
        self.client.force_login(self.alice)
        manifest, tgz = make_npm_tgz("targz-npm", "1.0.0", deps={})
        r = self.client.post("/upload/", {"repository": self.npm.pk,
                                          "file": SimpleUploadedFile("targz-npm-1.0.0.tar.gz", tgz)})
        self.assertEqual(r.status_code, 302)
        pf = PackageFile.objects.get(version__package__name="targz-npm")
        self.assertEqual(pf.filename, "targz-npm-1.0.0.tgz")  # npm clients always get a .tgz
        fn, data = make_sdist("py-in-npm", "1.0")
        r = self.client.post("/upload/", {"repository": self.npm.pk, "file": SimpleUploadedFile(fn, data)},
                             follow=True)
        self.assertContains(r, "is a Python package")
        self.assertFalse(Package.objects.filter(name="py-in-npm").exists())

    def test_folder_import_routes_ambiguous_tarballs(self):
        import os
        import shutil
        from registry import importers
        root = tempfile.mkdtemp(prefix="hub-types-")
        try:
            _, npm_tgz = make_npm_tgz("amb-npm", "1.0.0", deps={})
            fn_zip, zip_data = make_sdist_format("amb-py", "1.0", "zip")
            _, sdist = make_sdist("amb-py", "2.0")
            for name, data in (("amb-npm-1.0.0.tar.gz", npm_tgz), (fn_zip, zip_data),
                               ("amb-py-2.0.tar.gz", sdist), ("readme.txt", b"x")):
                with open(os.path.join(root, name), "wb") as fh:
                    fh.write(data)
            files, _ = importers.scan_import_dir(root, self.pypi, self.npm)
            self.assertEqual({f.relpath: (f.ecosystem, f.kind) for f in files},
                             {"amb-npm-1.0.0.tar.gz": ("node", "npm"), "amb-py-1.0.zip": ("python", "sdist"),
                              "amb-py-2.0.tar.gz": ("python", "sdist")})
            jobs, unrouted = importers.import_folder([f.relpath for f in files] + ["readme.txt"], self.pypi,
                                                     self.npm, self.admin, root=root)
            self.assertEqual(unrouted, ["readme.txt"])
            self.assertEqual(sorted((j.repository.slug, j.imported, j.failed) for j in jobs),
                             [("npm", 1, 0), ("pypi", 2, 0)])
        finally:
            shutil.rmtree(root, ignore_errors=True)


class InvalidNameTests(HubTestCase):
    def upload(self, repo, filename, data, user=None):
        self.client.force_login(user or self.alice)
        return self.client.post("/upload/", {"repository": repo.pk, "file": SimpleUploadedFile(filename, data)},
                                follow=True)

    def test_fixers(self):
        from registry import metadata as md
        self.assertEqual(md.fix_npm_name("JSONStream"), "jsonstream")
        self.assertEqual(md.fix_npm_name("My Pkg!"), "my-pkg")
        self.assertEqual(md.fix_npm_name("@Scope/Some_Thing"), "@scope/some_thing")
        self.assertEqual(md.fix_npm_name("_private"), "private")
        self.assertEqual(md.fix_npm_name("!!!"), "")
        self.assertEqual(md.fix_python_name("bad name!"), "bad-name")
        self.assertEqual(md.fix_python_name("-x-"), "x")
        self.assertEqual(md.fix_python_name("***"), "")
        self.assertEqual(md.python_filename_for("old.pkg-1.0-py3-none-any.whl", "old.pkg", "new-pkg"),
                         "new_pkg-1.0-py3-none-any.whl")

    def test_npm_legacy_uppercase_name_is_renamed_and_still_resolves(self):
        manifest, tgz = make_npm_tgz("JSONStream", "1.3.5", deps={})
        r = self.upload(self.npm, "JSONStream-1.3.5.tgz", tgz)
        self.assertContains(r, "stored as")
        pkg = Package.objects.get(repository=self.npm, name="jsonstream")
        self.assertEqual(pkg.original_name, "JSONStream")
        doc = self.client.get("/node/npm/JSONStream").json()
        self.assertEqual(doc["name"], "jsonstream")
        self.assertEqual(doc["versions"]["1.3.5"]["name"], "jsonstream")
        tarball = doc["versions"]["1.3.5"]["dist"]["tarball"]
        self.assertTrue(tarball.endswith("/jsonstream-1.3.5.tgz"))
        self.assertEqual(self.client.get(tarball.replace("http://testserver", "")).status_code, 200)
        self.assertTrue(AuditEvent.objects.filter(action="package_renamed", package=pkg).exists())

    def test_npm_invalid_characters_renamed(self):
        manifest, tgz = make_npm_tgz("My Pkg!", "1.0.0", deps={})
        self.upload(self.npm, "my-pkg-1.0.0.tgz", tgz)
        pkg = Package.objects.get(repository=self.npm, name="my-pkg")
        self.assertEqual(Package.lookup(self.npm, "My Pkg!"), pkg)

    def test_rename_can_be_switched_off(self):
        site = SiteSettings.get()
        SiteSettings.objects.filter(pk=site.pk).update(rename_invalid_names=False)
        cache.clear()
        manifest, tgz = make_npm_tgz("JSONStream", "1.3.5", deps={})
        self.assertContains(self.upload(self.npm, "JSONStream-1.3.5.tgz", tgz), "Invalid npm package name")
        fn, data = make_sdist("real-name", "1.0")
        r = self.twine_upload(self.alice_publish, "other-name-1.0.tar.gz", data)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Package.objects.filter(name__in=["jsonstream", "other-name"]).exists())

    def test_python_metadata_mismatch_fixes_file_name(self):
        _, data = make_sdist("real-name", "1.0")
        r = self.twine_upload(self.alice_publish, "other-name-1.0.tar.gz", data)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn(b"renamed to 'real_name-1.0.tar.gz'", r.content)
        pf = PackageFile.objects.get(version__package__normalized_name="real-name")
        self.assertEqual(pf.filename, "real_name-1.0.tar.gz")

    def test_python_invalid_name_renames_file(self):
        fn, data = make_sdist("bad name!", "1.0")
        r = self.twine_upload(self.alice_publish, fn, data)
        self.assertEqual(r.status_code, 200, r.content)
        pf = PackageFile.objects.get(version__package__normalized_name="bad-name")
        self.assertEqual(pf.filename, "bad_name-1.0.tar.gz")
        self.assertEqual(pf.version.package.original_name, "bad name!")
        self.assertContains(self.client.get("/python/pypi/simple/bad-name/"), "bad_name-1.0.tar.gz")

    def test_admin_rename(self):
        fn, data = make_wheel("old_pkg", "1.0.0", ())
        self.twine_upload(self.alice_publish, fn, data)
        manifest, tgz = make_npm_tgz("old-npm", "1.0.0", deps={})
        self.upload(self.npm, "old-npm-1.0.0.tgz", tgz)
        # owners who are not administrators cannot rename
        self.client.force_login(self.alice)
        self.client.post(reverse("registry:package_action", args=["pypi", "old_pkg"]),
                         {"action": "rename", "new_name": "new-pkg"})
        self.assertTrue(Package.objects.filter(normalized_name="old-pkg").exists())

        self.client.force_login(self.admin)
        url = reverse("registry:package_action", args=["pypi", "old_pkg"])
        r = self.client.post(url, {"action": "rename", "new_name": "new-pkg"})
        self.assertEqual(r.status_code, 302)
        pkg = Package.objects.get(normalized_name="new-pkg")
        self.assertEqual(pkg.original_name, "old_pkg")
        self.assertEqual(PackageFile.objects.get(version__package=pkg).filename, "new_pkg-1.0.0-py3-none-any.whl")
        self.assertContains(self.client.get("/python/pypi/simple/new-pkg/"), "new_pkg-1.0.0-py3-none-any.whl")

        url = reverse("registry:package_action", args=["npm", "old-npm"])
        self.client.post(url, {"action": "rename", "new_name": "Bad Name"})  # invalid: refused
        self.assertTrue(Package.objects.filter(repository=self.npm, name="old-npm").exists())
        self.client.post(url, {"action": "rename", "new_name": "@hub/new-npm"})
        doc = self.client.get("/node/npm/old-npm").json()  # old name still resolves
        self.assertEqual(doc["name"], "@hub/new-npm")
        self.assertTrue(doc["versions"]["1.0.0"]["dist"]["tarball"].endswith("/new-npm-1.0.0.tgz"))


class WrongFileNameTests(HubTestCase):
    def test_wheel_without_version_and_tags_is_renamed(self):
        self.client.force_login(self.alice)
        r = self.client.post("/upload/", {"repository": self.pypi.pk,
                                          "file": SimpleUploadedFile("annotated_doc.whl", make_tagged_wheel())},
                             follow=True)
        self.assertContains(r, "renamed to &#x27;annotated_doc-0.0.4-py3-none-any.whl&#x27;")
        pf = PackageFile.objects.get(version__package__normalized_name="annotated-doc")
        self.assertEqual((pf.filename, pf.packagetype, pf.python_version, pf.version.version),
                         ("annotated_doc-0.0.4-py3-none-any.whl", "bdist_wheel", "py3", "0.0.4"))
        self.assertContains(self.client.get("/python/pypi/simple/annotated-doc/"),
                            "annotated_doc-0.0.4-py3-none-any.whl")
        # the same badly named file again is recognised as already present
        r = self.twine_upload(self.alice_publish, "annotated_doc.whl", make_tagged_wheel())
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"already exists", r.content)

    def test_twine_and_other_wrong_names(self):
        data = make_tagged_wheel("Annotated.Doc", "1.0", ("py2-none-any", "py3-none-any"))
        r = self.twine_upload(self.alice_publish, "annotated-doc-1.0-py3-none-any.whl", data)  # name split wrong
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(PackageFile.objects.filter(filename="annotated_doc-1.0-py2.py3-none-any.whl").exists())
        data = make_tagged_wheel("annotated-doc", "2.0")
        r = self.twine_upload(self.alice_publish, "annotated_doc-9.9-py3-none-any.whl", data)  # wrong version
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(PackageFile.objects.filter(filename="annotated_doc-2.0-py3-none-any.whl").exists())
        _, sdist = make_sdist("annotated-doc", "3.0")
        r = self.twine_upload(self.alice_publish, "annotated_doc.tar.gz", sdist)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(PackageFile.objects.filter(filename="annotated_doc-3.0.tar.gz").exists())

    def test_wheel_without_tags_cannot_be_fixed(self):
        _, data = make_wheel("no_tags", "1.0", ())  # no WHEEL file inside
        r = self.twine_upload(self.alice_publish, "no_tags.whl", data)
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"tags", r.content)

    def test_rejected_when_renaming_is_off(self):
        site = SiteSettings.get()
        SiteSettings.objects.filter(pk=site.pk).update(rename_invalid_names=False)
        cache.clear()
        r = self.twine_upload(self.alice_publish, "annotated_doc.whl", make_tagged_wheel())
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"Invalid wheel filename", r.content)

    def test_folder_import_shows_and_uses_fixed_name(self):
        import os
        import shutil
        from registry import importers
        root = tempfile.mkdtemp(prefix="hub-names-")
        try:
            with open(os.path.join(root, "annotated_doc.whl"), "wb") as fh:
                fh.write(make_tagged_wheel())
            [f] = importers.scan_import_dir(root, self.pypi, self.npm)[0]
            self.assertEqual((f.name, f.version, f.stored_filename, f.present),
                             ("annotated-doc", "0.0.4", "annotated_doc-0.0.4-py3-none-any.whl", False))
            [job], _ = importers.import_folder(["annotated_doc.whl"], self.pypi, self.npm, self.admin, root=root)
            self.assertEqual(job.imported, 1)
            self.assertIn("renamed to 'annotated_doc-0.0.4-py3-none-any.whl'", job.log)
            [f] = importers.scan_import_dir(root, self.pypi, self.npm)[0]
            self.assertTrue(f.present)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class ApiKeySettingTests(HubTestCase):
    def setUp(self):
        super().setUp()
        fn, data = make_wheel("keyed_pkg", "1.0.0", ())
        self.twine_upload(self.alice_publish, fn, data)
        manifest, tgz = make_npm_tgz("keyed-npm", "1.0.0", deps={})
        self.npm_publish(self.alice_publish, manifest, tgz)
        self.wheel_url = "/python/pypi/packages/keyed-pkg/keyed_pkg-1.0.0-py3-none-any.whl"

    def set(self, **fields):
        SiteSettings.objects.filter(pk=SiteSettings.get().pk).update(**fields)
        cache.clear()

    def test_not_required_by_default(self):
        self.assertEqual(self.client.get("/python/pypi/simple/keyed-pkg/").status_code, 200)
        self.assertEqual(self.client.get(self.wheel_url).status_code, 200)
        self.assertEqual(self.client.get("/node/npm/keyed-npm").status_code, 200)
        r = self.client.get("/docs/")
        self.assertContains(r, "No API key is needed to install packages")
        self.assertNotContains(r, "__token__:&lt;API_KEY&gt;@")
        self.assertNotContains(r, "registry=http://testserver/node/npm/\n//testserver/node/npm/:_authToken")
        self.assertContains(r, "pip install --index-url http://testserver/python/pypi/simple/ PACKAGE")
        # computer setup for Windows and Linux, without a key
        self.assertContains(r, 'pip config set global.index-url "http://testserver/python/pypi/simple/"')
        self.assertContains(r, 'python3 -m pip config set global.index-url "http://testserver/python/pypi/simple/"')
        self.assertContains(r, "pip config set global.trusted-host testserver")
        self.assertContains(r, "npm config set registry http://testserver/node/npm/")
        self.assertNotContains(r, "chmod 600")
        r = self.client.get("/p/pypi/keyed-pkg/")
        self.assertNotContains(r, "&lt;API_KEY&gt;")

    def test_required(self):
        self.set(require_api_key=True)
        for url in ("/python/pypi/simple/", "/python/pypi/simple/keyed-pkg/", self.wheel_url, "/node/npm/keyed-npm",
                    "/node/npm/keyed-npm/1.0.0", "/node/npm/keyed-npm/-/keyed-npm-1.0.0.tgz"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 401, url)
        self.assertIn(b"API key is required", self.client.get(self.wheel_url).content)
        # a logged-in browser session is not an API key
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get("/python/pypi/simple/keyed-pkg/").status_code, 401)
        self.client.logout()
        # any valid token works, read scope included
        self.assertEqual(self.client.get("/python/pypi/simple/keyed-pkg/",
                                         HTTP_AUTHORIZATION=basic(self.alice_read)).status_code, 200)
        self.assertEqual(self.client.get(self.wheel_url, HTTP_AUTHORIZATION=basic(self.alice_read)).status_code, 200)
        self.assertEqual(self.client.get("/node/npm/keyed-npm",
                                         HTTP_AUTHORIZATION=f"Bearer {self.alice_read}").status_code, 200)
        # web pages stay public (that is the separate authentication setting)
        self.assertEqual(self.client.get("/p/pypi/keyed-pkg/").status_code, 200)

        r = self.client.get("/docs/")
        self.assertContains(r, "An API key is required to install packages")
        self.assertContains(r, "pip install --index-url http://__token__:&lt;API_KEY&gt;@testserver/python/pypi/simple/ PACKAGE")
        self.assertContains(r, "//testserver/node/npm/:_authToken=&lt;API_KEY&gt;")
        self.assertNotContains(r, "No API key is needed")
        # computer setup with the key
        self.assertContains(r, 'pip config set global.index-url "http://__token__:&lt;API_KEY&gt;@testserver/python/pypi/simple/"')
        self.assertContains(r, 'npm config set "//testserver/node/npm/:_authToken=&lt;API_KEY&gt;"')
        self.assertContains(r, "chmod 600 ~/.config/pip/pip.conf ~/.npmrc")
        r = self.client.get("/p/pypi/keyed-pkg/")
        self.assertContains(r, "__token__:&lt;API_KEY&gt;@testserver")
        r = self.client.get("/p/npm/keyed-npm/")
        self.assertContains(r, ":_authToken=&lt;API_KEY&gt;")

    def test_implied_by_access_mode(self):
        self.set(access_mode=SiteSettings.ACCESS_DOWNLOADS)
        self.assertTrue(SiteSettings.get().api_key_required)
        self.assertContains(self.client.get("/docs/"), "An API key is required to install packages")

    def test_private_repository_shows_key_only_there(self):
        Repository.objects.create(name="Private", slug="secret-py", ecosystem="python", is_private=True)
        RepositoryMember.objects.create(repository=Repository.objects.get(slug="secret-py"), user=self.alice)
        self.client.force_login(self.alice)
        r = self.client.get("/docs/")
        self.assertContains(r, "No API key is needed to install packages")
        self.assertContains(r, "__token__:&lt;API_KEY&gt;@testserver/python/secret-py/simple/")
        self.assertContains(r, "pip install --index-url http://testserver/python/pypi/simple/ PACKAGE")


PIP_UA = ('pip/25.0.1 {"ci":null,"cpu":"AMD64","implementation":{"name":"CPython","version":"3.12.0"},'
          '"installer":{"name":"pip","version":"25.0.1"},"python":"3.12.0","system":{"name":"Windows","release":"10"}}')
NPM_UA = "npm/11.0.0 node/v22.11.0 win32 x64 workspaces/false"


class ClientOnlyDownloadTests(HubTestCase):
    def setUp(self):
        super().setUp()
        fn, data = make_wheel("scrape_me", "1.0.0", ())
        self.twine_upload(self.alice_publish, fn, data)
        manifest, tgz = make_npm_tgz("scrape-npm", "1.0.0", deps={})
        self.npm_publish(self.alice_publish, manifest, tgz)
        self.wheel = "/python/pypi/packages/scrape-me/scrape_me-1.0.0-py3-none-any.whl"
        self.tgz = "/node/npm/scrape-npm/-/scrape-npm-1.0.0.tgz"
        SiteSettings.objects.filter(pk=SiteSettings.get().pk).update(package_manager_only=True)
        cache.clear()

    def test_identify(self):
        from django.test import RequestFactory
        from registry import clients
        rf = RequestFactory()
        cases = {PIP_UA: "pip", NPM_UA: "npm",
                 'uv/0.5.0 {"installer":{"name":"uv","version":"0.5.0"},"python":"3.12.1"}': "uv",
                 "yarn/1.22.22 npm/? node/v20.11.0 linux x64": "yarn",
                 "pnpm/9.12.0 npm/? node/v20.11.0 darwin arm64": "pnpm",
                 "curl/8.4.0": None, "Wget/1.21": None, "python-requests/2.32.3": None,
                 "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0": None,
                 "pip/25.0": None, 'pip/25.0 {"installer":{"name":"curl"},"python":"3.12"}': None,
                 "Scrapy/2.11 (+https://scrapy.org)": None, "npm/11.0.0": None}
        for ua, expected in cases.items():
            self.assertEqual(clients.identify(rf.get("/", HTTP_USER_AGENT=ua)), expected, ua)

    def test_only_pip_and_npm_can_download(self):
        for ua in ("", "curl/8.4.0", "python-requests/2.32.3", "Mozilla/5.0 Chrome/131.0", NPM_UA):
            r = self.client.get(self.wheel, HTTP_USER_AGENT=ua)
            self.assertEqual(r.status_code, 403, ua)
        self.assertIn(b"only available through pip", self.client.get(self.wheel).content)
        self.assertEqual(self.client.get(self.wheel, HTTP_USER_AGENT=PIP_UA).status_code, 200)
        self.assertEqual(self.client.get(self.tgz, HTTP_USER_AGENT=PIP_UA).status_code, 403)
        self.assertEqual(self.client.get(self.tgz, HTTP_USER_AGENT=NPM_UA).status_code, 200)
        # indexes stay readable, so pip / npm can resolve
        self.assertEqual(self.client.get("/python/pypi/simple/scrape-me/").status_code, 200)
        self.assertTrue(AuditEvent.objects.filter(action="download_denied", message__contains="only available").exists())

    def test_allowed_clients_setting(self):
        SiteSettings.objects.filter(pk=SiteSettings.get().pk).update(allowed_clients="uv,npm")
        cache.clear()
        self.assertEqual(self.client.get(self.wheel, HTTP_USER_AGENT=PIP_UA).status_code, 403)
        uv = 'uv/0.5.0 {"installer":{"name":"uv","version":"0.5.0"},"python":"3.12.1"}'
        self.assertEqual(self.client.get(self.wheel, HTTP_USER_AGENT=uv).status_code, 200)

    def test_web_download_hidden_and_refused_except_for_admins(self):
        pf = PackageFile.objects.get(filename="scrape_me-1.0.0-py3-none-any.whl")
        self.client.force_login(self.bob)
        r = self.client.get("/p/pypi/scrape-me/")
        self.assertNotContains(r, reverse("registry:download", args=[pf.pk]))
        self.assertContains(r, "pip/npm only")
        r = self.client.get(reverse("registry:download", args=[pf.pk]))
        self.assertEqual(r.status_code, 302)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/p/pypi/scrape-me/"), reverse("registry:download", args=[pf.pk]))
        self.assertEqual(self.client.get(reverse("registry:download", args=[pf.pk])).status_code, 200)

    def test_settings_form_saves_clients(self):
        self.client.force_login(self.admin)
        from console.forms import SiteSettingsForm
        form = SiteSettingsForm(instance=SiteSettings.get())
        data = {k: v for k, v in form.initial.items() if v is not None and not isinstance(v, bool)}
        data.update({k: "on" for k, v in form.initial.items() if v is True})
        data["allowed_clients"] = ["pip", "pnpm"]
        r = self.client.post(reverse("console:settings"), data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        cache.clear()
        self.assertEqual(SiteSettings.get().allowed_clients, "pip,pnpm")


class UploadControlTests(HubTestCase):
    def set_approval(self, mode):
        SiteSettings.objects.filter(pk=SiteSettings.get().pk).update(upload_approval=mode)
        cache.clear()

    def test_new_package_waits_for_approval(self):
        self.set_approval("new")
        fn, data = make_wheel("held_pkg", "1.0.0", ())
        self.assertEqual(self.twine_upload(self.alice_publish, fn, data).status_code, 200)
        v = Package.objects.get(normalized_name="held-pkg").versions.get()
        self.assertFalse(v.approved)
        url = "/python/pypi/packages/held-pkg/" + fn
        # hidden from pip, npm-style lookups, listings and anonymous visitors
        self.assertEqual(self.client.get("/python/pypi/simple/held-pkg/").status_code, 404)
        self.assertNotContains(self.client.get("/python/pypi/simple/"), "held-pkg")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get("/packages/"), "held_pkg")
        self.assertEqual(self.client.get("/p/pypi/held-pkg/").status_code, 404)
        # the uploader sees it with a notice
        self.client.force_login(self.alice)
        self.assertContains(self.client.get("/p/pypi/held-pkg/"), "Waiting for approval")
        # admin approves
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("console:approvals")), "held_pkg")
        self.client.post(reverse("console:approvals"), {"action": "approve", "ids": [v.pk]})
        v.refresh_from_db()
        self.assertTrue(v.approved)
        self.client.logout()
        self.assertEqual(self.client.get("/python/pypi/simple/held-pkg/").status_code, 200)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertTrue(AuditEvent.objects.filter(action="version_approved").exists())
        # "new" mode: further versions of an approved package go straight through
        fn2, data2 = make_wheel("held_pkg", "1.1.0", ())
        self.twine_upload(self.alice_publish, fn2, data2)
        self.assertTrue(Package.objects.get(normalized_name="held-pkg").versions.get(version="1.1.0").approved)

    def test_all_mode_and_reject(self):
        self.set_approval("all")
        manifest, tgz = make_npm_tgz("held-npm", "1.0.0", deps={})
        self.npm_publish(self.alice_publish, manifest, tgz)
        self.assertEqual(self.client.get("/node/npm/held-npm").status_code, 404)
        self.set_approval("off")
        Package.objects.get(name="held-npm").versions.update(approved=True)
        self.set_approval("all")
        manifest, tgz = make_npm_tgz("held-npm", "2.0.0", deps={})
        self.npm_publish(self.alice_publish, manifest, tgz)
        doc = self.client.get("/node/npm/held-npm").json()
        self.assertEqual(list(doc["versions"]), ["1.0.0"])
        self.assertEqual(doc["dist-tags"]["latest"], "1.0.0")
        pending = Package.objects.get(name="held-npm").versions.get(version="2.0.0")
        self.client.force_login(self.admin)
        self.client.post(reverse("console:approvals"), {"action": "reject", "ids": [pending.pk], "reason": "spam"})
        self.assertFalse(Package.objects.get(name="held-npm").versions.filter(version="2.0.0").exists())
        self.assertTrue(AuditEvent.objects.filter(action="version_rejected", message="spam").exists())

    def test_admin_uploads_and_imports_skip_approval(self):
        self.set_approval("all")
        _, admin_token = APIToken.issue(self.admin, "pub", scope=APIToken.SCOPE_PUBLISH)
        fn, data = make_wheel("admin_pkg", "1.0.0", ())
        self.twine_upload(admin_token, fn, data)
        self.assertTrue(Package.objects.get(normalized_name="admin-pkg").versions.get().approved)

    def test_block_user_uploads(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("console:user_action", args=[self.alice.pk]), {"action": "toggle_upload_block"})
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.upload_blocked)
        fn, data = make_wheel("blocked_upl", "1.0.0", ())
        r = self.twine_upload(self.alice_publish, fn, data)
        self.assertEqual(r.status_code, 403)
        self.assertIn(b"Uploads have been disabled", r.content)

    def test_console_packages_owner_filter(self):
        fn, data = make_wheel("alices_pkg", "1.0.0", ())
        self.twine_upload(self.alice_publish, fn, data)
        fn, data = make_wheel("bobs_pkg", "1.0.0", ())
        self.twine_upload(self.bob_publish, fn, data)
        self.client.force_login(self.admin)
        r = self.client.get(reverse("console:packages") + "?owner=alice")
        self.assertContains(r, "alices_pkg")
        self.assertNotContains(r, "bobs_pkg")
        # admins manage any user's package
        self.assertEqual(self.client.get(reverse("registry:package_manage", args=["pypi", "bobs_pkg"])).status_code, 200)


class MarkdownTests(HubTestCase):
    def test_package_description_rendered_safely(self):
        fn, data = make_wheel("md_pkg", "1.0.0", ())
        self.twine_upload(self.alice_publish, fn, data)
        Package.objects.filter(normalized_name="md-pkg").update(
            description="# Title\n\nSome **bold** and `code`.\n\n<script>alert(1)</script>\n\n| a | b |\n|---|---|\n| 1 | 2 |",
            description_content_type="text/markdown")
        r = self.client.get("/p/pypi/md-pkg/")
        self.assertContains(r, "<h1>Title</h1>", html=False)
        self.assertContains(r, "<strong>bold</strong>")
        self.assertContains(r, "<td>1</td>")
        self.assertNotContains(r, "<script>alert(1)")
        Package.objects.filter(normalized_name="md-pkg").update(description="Plain *text*", description_content_type="text/x-rst")
        cache.clear()
        self.assertContains(self.client.get("/p/pypi/md-pkg/"), '<div class="markdown rst"><p>Plain <em>text</em></p>')
        Package.objects.filter(normalized_name="md-pkg").update(description_content_type="text/plain")
        self.assertContains(self.client.get("/p/pypi/md-pkg/"), '<pre class="readme-plain">Plain *text*</pre>')

    def test_forum_posts_markdown_and_preview(self):
        self.client.force_login(self.alice)
        cat = Category.objects.get(slug="general")
        r = self.client.post(reverse("forum:new_topic", args=[cat.slug]),
                             {"title": "MD", "body": "Hello **world**\nnext line\n\n```\ncode <b>\n```\n\n"
                                                    "[x](javascript:alert(1)) https://example.com"})
        topic = Topic.objects.get(title="MD")
        r = self.client.get(topic.get_absolute_url())
        self.assertContains(r, "<strong>world</strong><br>")
        self.assertContains(r, "code &lt;b&gt;")
        self.assertContains(r, '<a href="https://example.com" rel="nofollow noopener noreferrer">')
        self.assertNotContains(r, "javascript:")
        self.assertContains(r, "Markdown supported")
        r = self.client.post(reverse("forum:preview"), {"body": "*hi*"})
        self.assertEqual(r.content.decode().strip(), "<p><em>hi</em></p>")
        self.client.logout()
        self.assertEqual(self.client.post(reverse("forum:preview"), {"body": "x"}).status_code, 302)


class VersioningTests(TestCase):
    def test_sorting(self):
        from registry.versioning import latest, sort_versions
        self.assertEqual(sort_versions(["1.10.0", "1.2.0", "1.9.0rc1"], "python"), ["1.2.0", "1.9.0rc1", "1.10.0"])
        self.assertEqual(latest(["1.0.0", "2.0.0-beta.1", "1.5.0"], "node"), "1.5.0")
        self.assertEqual(sort_versions(["1.0.0-alpha", "1.0.0", "1.0.0-beta.2", "1.0.0-beta.11"], "node"),
                         ["1.0.0-alpha", "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0"])


def make_image(fmt="PNG", size=(400, 300), color=(200, 30, 30)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, fmt)
    return buf.getvalue()


class RegistrationIdentityTests(HubTestCase):
    def register(self, username, name="Dave Doe", phone="+44 20 7946 0958"):
        return self.client.post("/accounts/register/", {"username": username, "name": name, "phone": phone,
                                                        "password1": "Sup3r-secret-pw", "password2": "Sup3r-secret-pw"})

    def test_register_with_user_id_name_and_phone(self):
        r = self.client.get("/accounts/register/")
        self.assertContains(r, "User ID")
        self.assertContains(r, 'type="tel"')
        self.assertNotContains(r, "mail")
        self.assertEqual(self.register("Dave2").status_code, 302)
        dave = User.objects.get(username="Dave2")
        self.assertEqual((dave.name, dave.phone), ("Dave Doe", "+442079460958"))   # separators are dropped
        self.assertFalse({"email", "first_name", "last_name"} & {f.name for f in User._meta.get_fields()})

    def test_register_rejects_bad_input(self):
        for user_id in ("bad_id", "jo hn", "j\u00f6rg", "a-b", "dave.x", "\u0434\u0430\u0432", "x@y"):
            r = self.register(user_id)
            self.assertContains(r, "only English letters", msg_prefix=user_id)
        self.assertContains(self.register("ALICE"), "That user ID is already taken")   # case-insensitive
        r = self.register("erin", name="", phone="")
        self.assertEqual(r.context["form"].errors.keys(), {"name", "phone"})
        for bad in ("call me", "12a34", "++1", "+"):
            self.assertContains(self.register("erin", phone=bad), "Enter a phone number using numbers only", msg_prefix=bad)
        self.assertFalse(User.objects.filter(username__iexact="erin").exists())
        # any series of numbers is accepted, short or long
        for i, phone in enumerate(("1", "12-34", "0" * 32)):
            self.client.logout()
            self.assertEqual(self.register(f"erin{i}", phone=phone).status_code, 302, phone)
        self.assertEqual(User.objects.get(username="erin1").phone, "1234")

    def test_profile_and_admin_create_user(self):
        self.client.force_login(self.alice)
        r = self.client.post("/accounts/profile/", {"action": "profile", "name": "Alice B.", "phone": "(555) 010-9999",
                                                    "bio": "", "website": "", "location": ""})
        self.assertEqual(r.status_code, 302)
        self.alice.refresh_from_db()
        self.assertEqual((self.alice.name, self.alice.phone), ("Alice B.", "5550109999"))
        r = self.client.post("/accounts/profile/", {"action": "profile", "name": "", "phone": "",
                                                    "bio": "", "website": "", "location": ""})
        self.assertEqual(r.context["form"].errors.keys(), {"name", "phone"})
        # the public profile shows the name, never the phone number
        r = self.client.get("/accounts/u/alice/")
        self.assertContains(r, "Alice B.")
        self.assertNotContains(r, "5550109999")
        # admins create users with a user ID, name and phone number
        self.client.force_login(self.admin)
        r = self.client.post(reverse("console:users"), {"username": "gina_x", "name": "Gina", "phone": "+15550100004",
                                                        "password": "gina-pass-123"})
        self.assertContains(r, "only English letters")
        r = self.client.post(reverse("console:users"), {"username": "gina", "name": "Gina", "phone": "+1 555 010 0004",
                                                        "password": "gina-pass-123"})
        gina = User.objects.get(username="gina")
        self.assertEqual((gina.name, gina.phone), ("Gina", "+15550100004"))
        self.assertTrue(gina.check_password("gina-pass-123"))
        r = self.client.get(reverse("console:users") + "?q=0100004")
        self.assertEqual([u.username for u in r.context["page"]], ["gina"])


class AvatarTests(HubTestCase):
    def test_avatar_upload_serve_remove(self):
        self.client.force_login(self.alice)
        r = self.client.post("/accounts/profile/", {"action": "avatar",
                                                    "avatar": SimpleUploadedFile("me.png", make_image(), "image/png")})
        self.assertEqual(r.status_code, 302)
        self.alice.refresh_from_db()
        self.assertTrue(self.alice.avatar.name.endswith(".webp"))
        from PIL import Image
        with self.alice.avatar.open("rb") as f:
            img = Image.open(f)
            self.assertEqual((img.format, img.size), ("WEBP", (256, 256)))
        r = self.client.get(self.alice.avatar_url)
        self.assertEqual(r["Content-Type"], "image/webp")
        self.assertEqual(b"".join(r.streaming_content)[:4], b"RIFF")  # reading it all closes the file
        # shown on the profile page, in the top bar and on the public profile
        self.assertContains(self.client.get("/accounts/profile/"), self.alice.avatar_url)
        self.assertContains(self.client.get("/accounts/u/alice/"), self.alice.avatar_url)
        # replacing deletes the old file
        old = self.alice.avatar.name
        self.client.post("/accounts/profile/", {"action": "avatar",
                                                "avatar": SimpleUploadedFile("me.jpg", make_image("JPEG"), "image/jpeg")})
        self.alice.refresh_from_db()
        self.assertNotEqual(self.alice.avatar.name, old)
        self.assertFalse(self.alice.avatar.storage.exists(old))
        # remove
        name = self.alice.avatar.name
        self.client.post("/accounts/profile/", {"action": "remove_avatar"})
        self.alice.refresh_from_db()
        self.assertFalse(self.alice.avatar)
        self.assertFalse(self.alice.avatar.storage.exists(name))
        self.assertEqual(self.client.get("/accounts/u/alice/avatar/").status_code, 404)

    def test_avatar_rejects_non_images(self):
        self.client.force_login(self.alice)
        for fn, data in [("x.png", b"<script>alert(1)</script>"), ("x.bmp", make_image("BMP"))]:
            r = self.client.post("/accounts/profile/", {"action": "avatar", "avatar": SimpleUploadedFile(fn, data)})
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "PNG, JPEG, GIF or WebP")
        self.alice.refresh_from_db()
        self.assertFalse(self.alice.avatar)


class HomePageSectionsTests(HubTestCase):
    def test_contributors_and_growth(self):
        r = self.client.get("/")
        self.assertContains(r, "No uploads yet.")
        self.assertContains(r, "No packages yet.")
        for v in ("1.0.0", "1.1.0", "1.2.0"):
            fn, data = make_wheel(version=v)
            self.assertEqual(self.twine_upload(self.alice_publish, fn, data).status_code, 200)
        fn, data = make_sdist(name="bob-pkg")
        self.assertEqual(self.twine_upload(self.bob_publish, fn, data).status_code, 200)
        manifest, tgz = make_npm_tgz()
        self.assertEqual(self.npm_publish(self.bob_publish, manifest, tgz).status_code, 201)

        r = self.client.get("/")
        contributors = r.context["contributors"]
        self.assertEqual([(c.username, c.uploads, c.packages) for c in contributors],
                         [("alice", 3, 1), ("bob", 2, 2)])
        self.assertContains(r, "Top contributors")
        self.assertContains(r, 'class="card contributor-card"', count=2)
        self.assertContains(r, "/static/img/avatar-default.svg")   # neither has a picture: default person
        growth = r.context["growth"]
        self.assertEqual(growth["step"], "day")
        self.assertEqual(growth["points"][0]["python"] + growth["points"][0]["node"], 0)  # starts at zero
        self.assertEqual((growth["points"][-1]["python"], growth["points"][-1]["node"]), (2, 1))
        self.assertContains(r, 'id="growth-data"')
        self.assertContains(r, "Show as table")

        # suspended users and uploads waiting for approval are left out
        self.bob.suspend("x")
        self.assertEqual([c.username for c in self.client.get("/").context["contributors"]], ["alice"])


class ForumLayoutTests(HubTestCase):
    def post_topic(self, user, slug, title, body="Body text"):
        self.client.force_login(user)
        return self.client.post(reverse("forum:new_discussion"), {"category": Category.objects.get(slug=slug).pk,
                                                                  "title": title, "body": body})

    def test_front_page_announcements_and_new_discussions(self):
        self.post_topic(self.admin, "announcements", "Maintenance on Friday", "The hub will be **down** for an hour.")
        self.post_topic(self.alice, "python", "Old question")
        self.post_topic(self.bob, "help", "Newest question")
        old = Topic.objects.get(title="Old question")
        self.client.post(old.get_absolute_url(), {"body": "bump"})   # makes it the most recently active

        r = self.client.get(reverse("forum:index"))
        self.assertContains(r, "Announcements")
        self.assertContains(r, "Maintenance on Friday")
        self.assertContains(r, "The hub will be down for an hour.")       # Markdown excerpt, as plain text
        self.assertContains(r, '<span class="badge ok">new</span>')
        titles = [t.title for t in r.context["page"]]
        self.assertEqual(titles, ["Newest question", "Old question"])     # newest first, no announcements
        self.assertEqual([t.title for t in self.client.get(reverse("forum:index") + "?sort=active").context["page"]],
                         ["Old question", "Newest question"])
        # sidebar lists every category with its topic count, current one highlighted
        r = self.client.get(reverse("forum:category", args=["help"]))
        cats = {c.slug: c.topic_count for c in r.context["sidebar_categories"]}
        self.assertEqual((cats["announcements"], cats["help"], cats["general"]), (1, 1, 0))
        self.assertContains(r, 'class="active" title="Problems installing')
        self.assertContains(self.client.get(old.get_absolute_url()), "All discussions")
        # forum-wide search
        r = self.client.get(reverse("forum:index") + "?q=bump")
        self.assertEqual([t.title for t in r.context["page"]], ["Old question"])

    def test_new_discussion_categories(self):
        self.client.force_login(self.alice)
        r = self.client.get(reverse("forum:new_discussion") + "?category=help")
        choices = [c.slug for c in r.context["form"].fields["category"].queryset]
        self.assertNotIn("announcements", choices)                          # admin-only category hidden
        self.assertEqual(r.context["form"].initial["category"].slug, "help")
        r = self.post_topic(self.alice, "announcements", "Sneaky")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Topic.objects.filter(title="Sneaky").exists())
        self.post_topic(self.alice, "node", "npm question")
        self.assertEqual(Topic.objects.get(title="npm question").category.slug, "node")
        # the old per-category link fixes the category from the URL
        self.client.post(reverse("forum:new_topic", args=["general"]), {"title": "Via category", "body": "x",
                                                                       "category": Category.objects.get(slug="node").pk})
        self.assertEqual(Topic.objects.get(title="Via category").category.slug, "general")


class FAQTests(HubTestCase):
    def test_default_questions_on_faq_page(self):
        from core.faq_defaults import DEFAULT_FAQ
        from core.models import FAQ
        self.assertEqual(FAQ.objects.count(), len(DEFAULT_FAQ))
        r = self.client.get(reverse("core:faq"))
        for q in ("How do I install a Python package with pip?", "How do I upload a Python package?",
                  "My account is suspended. What does that mean?"):
            self.assertContains(r, q)
        # {HUB} becomes the hub's address, Markdown is rendered
        self.assertContains(r, "pip install --index-url http://testserver/python/pypi/simple/ PACKAGE")
        self.assertNotContains(r, "{HUB}")
        self.assertContains(r, "<strong>Python</strong>")
        self.assertEqual([s["key"] for s in r.context["sections"]],
                         ["start", "install", "publish", "account", "access", "forum"])
        self.assertContains(self.client.get("/"), 'href="/faq/"')        # linked from the top bar

    def test_admin_manages_faq(self):
        from core.models import FAQ
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("console:faq")).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("console:faq")).status_code, 200)
        r = self.client.post(reverse("console:faq_new"), {"section": "install", "question": "Can I use conda?",
                                                          "answer": "No, use pip.", "order": 5, "is_published": "on"})
        self.assertEqual(r.status_code, 302)
        entry = FAQ.objects.get(question="Can I use conda?")
        self.assertEqual(self.client.get(reverse("core:faq")).context["sections"][1]["entries"][0], entry)
        # hide it
        self.client.post(reverse("console:faq_edit", args=[entry.pk]), {"section": "install", "question": entry.question,
                                                                        "answer": entry.answer, "order": 5})
        self.assertNotContains(self.client.get(reverse("core:faq")), "Can I use conda?")
        # delete a default question, then restore the defaults
        default = FAQ.objects.get(question="I forgot my password")
        self.client.post(reverse("console:faq_edit", args=[default.pk]), {"action": "delete"})
        self.assertFalse(FAQ.objects.filter(question="I forgot my password").exists())
        self.client.post(reverse("console:faq"), {"action": "restore_defaults"})
        self.assertTrue(FAQ.objects.filter(question="I forgot my password").exists())
        self.assertTrue(FAQ.objects.filter(question="Can I use conda?").exists())   # own questions are kept
        self.assertTrue(AuditEvent.objects.filter(action="settings_changed", message__startswith="FAQ").exists())


class ApiKeyWordingAndUserDownloadTests(HubTestCase):
    def test_pages_say_api_key(self):
        self.client.force_login(self.alice)
        r = self.client.get(reverse("tokens:list"))
        self.assertContains(r, "<h1>API keys</h1>")
        self.assertNotContains(r, "API token")
        self.assertContains(self.client.get("/docs/"), "API key")
        self.assertNotContains(self.client.get("/faq/"), "API token")
        # error messages for pip / npm
        fn, data = make_wheel()
        r = self.twine_upload(self.alice_read, fn, data)
        self.assertIn(b"This API key only has the 'read' scope", r.content)

    def test_downloads_counted_per_user_and_key(self):
        from registry.models import UserDownloadDay
        from tokens.models import APIToken
        fn, data = make_wheel()
        self.twine_upload(self.alice_publish, fn, data)
        url = f"/python/pypi/packages/demo-pkg/{fn}"
        self.set_require_key()
        for _ in range(3):
            r = self.client.get(url, HTTP_AUTHORIZATION=basic(self.bob_publish))
            self.assertEqual(r.status_code, 200)
            b"".join(r.streaming_content)
        self.assertEqual(self.client.get(url).status_code, 401)        # no key: refused, nothing counted
        day = UserDownloadDay.objects.get(user=self.bob)
        self.assertEqual((day.downloads, day.via_api_key, day.bytes), (3, 3, 3 * len(data)))
        self.assertEqual(APIToken.objects.get(user=self.bob, name="publish").download_count, 3)
        # a logged-in browser download (admin) is counted too, but not as an API key download
        cache.clear()
        SiteSettings.objects.update(require_api_key=False)
        cache.clear()
        self.client.force_login(self.alice)
        b"".join(self.client.get(reverse("registry:download", args=[PackageFile.objects.get().pk])).streaming_content)
        alice_day = UserDownloadDay.objects.get(user=self.alice)
        self.assertEqual((alice_day.downloads, alice_day.via_api_key), (1, 0))

        # admin report, CSV, users list and user page
        self.client.force_login(self.admin)
        r = self.client.get(reverse("console:user_downloads"))
        rows = list(r.context["page"])
        self.assertEqual([(x["u"].username, x["downloads"], x["via_api_key"]) for x in rows], [("bob", 3, 3), ("alice", 1, 0)])
        self.assertContains(r, "API keys are not required to install")
        csv_text = self.client.get(reverse("console:user_downloads") + "?format=csv").content.decode()
        self.assertIn("bob,3,3,", csv_text)
        users = {u.username: u.downloads_30d for u in self.client.get(reverse("console:users")).context["page"]}
        self.assertEqual((users["bob"], users["alice"], users["admin"]), (3, 1, 0))
        r = self.client.get(reverse("console:user_detail", args=[self.bob.pk]))
        self.assertEqual((r.context["downloads"]["today"], r.context["downloads"]["total"]), (3, 3))
        # the counters survive pruning of the audit log
        AuditEvent.objects.filter(action="download").delete()
        self.assertEqual(self.client.get(reverse("console:user_detail", args=[self.bob.pk])).context["downloads"]["total"], 3)

    def set_require_key(self):
        SiteSettings.objects.update(require_api_key=True)
        cache.clear()


class RstDescriptionTests(HubTestCase):
    def test_rst_rendered_safely(self):
        from core.templatetags.hub_markdown import readme
        src = ("Title\n=====\n\nSee `SQLAlchemy <http://www.sqlalchemy.org>`_.\n\n* one\n* two\n\n"
               ".. note:: Careful\n\n.. raw:: html\n\n   <script>alert(1)</script>\n\n"
               ".. include:: C:/Windows/win.ini\n\n`bad <javascript:alert(1)>`_\n")
        html = str(readme(src, "text/x-rst"))
        self.assertIn('<div class="markdown rst">', html)
        self.assertIn('<a href="http://www.sqlalchemy.org"', html)
        self.assertIn("<li>", html)
        self.assertIn("Careful", html)
        for bad in ("<script", "alert(1)</script>", "javascript:", "[fonts]", "`SQLAlchemy"):
            self.assertNotIn(bad, html)
        plain = str(readme("a < b\n  indented", "text/plain"))
        self.assertIn('<pre class="readme-plain">a &lt; b', plain)


class InstalledNpmImportTests(HubTestCase):
    def write(self, path, data):
        import os
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data))

    def make_tree(self, root):
        import os
        nm = os.path.join(root, "app", "node_modules")
        self.write(os.path.join(root, "app", "package.json"), {"name": "my-app", "version": "1.0.0", "private": True})
        self.write(os.path.join(nm, "left-pad", "package.json"),
                   {"name": "left-pad", "version": "1.3.0", "main": "index.js", "_resolved": "https://registry.npmjs.org/x",
                    "_integrity": "sha512-x", "dependencies": {"tiny": "^2.0.0"}})
        self.write(os.path.join(nm, "left-pad", "index.js"), "module.exports = 1;\n")
        self.write(os.path.join(nm, "left-pad", "README.md"), "# left-pad\n")
        self.write(os.path.join(nm, "left-pad", "test", "fixture", "package.json"), {"name": "fixture", "version": "0.0.1"})
        self.write(os.path.join(nm, "left-pad", "node_modules", "tiny", "package.json"), {"name": "tiny", "version": "2.0.1"})
        self.write(os.path.join(nm, "@acme", "util", "package.json"), {"name": "@acme/util", "version": "0.2.0"})
        self.write(os.path.join(nm, "@acme", "util", "lib", "index.js"), "export default 1;\n")
        self.write(os.path.join(nm, ".bin", "package.json"), {"name": "not-a-package", "version": "1.0.0"})
        self.write(os.path.join(nm, "broken", "package.json"), "{not json")
        self.write(os.path.join(root, "secret.txt"), "server secret")
        try:   # a link that points outside the package folder must not be packed
            os.symlink(os.path.join(root, "secret.txt"), os.path.join(nm, "left-pad", "leak.txt"))
        except (OSError, NotImplementedError):
            pass
        return nm

    def test_scan_pack_and_import(self):
        from registry import importers, npmdir
        with tempfile.TemporaryDirectory() as root:
            self.make_tree(root)
            files, _ = importers.scan_import_dir(root, self.pypi, self.npm)
            found = {f.relpath: (f.kind, f.name, f.version) for f in files}
            self.assertEqual(found, {
                "app/node_modules/@acme/util": ("npm_dir", "@acme/util", "0.2.0"),
                "app/node_modules/left-pad": ("npm_dir", "left-pad", "1.3.0"),
                "app/node_modules/left-pad/node_modules/tiny": ("npm_dir", "tiny", "2.0.1"),
            })
            # the packed tarball looks like npm pack output and is reproducible
            import os
            pad = os.path.join(root, "app", "node_modules", "left-pad")
            first, _ = npmdir.pack(pad)
            second, _ = npmdir.pack(pad)
            data = first.read()
            self.assertEqual(data, second.read())
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
                names = sorted(tf.getnames())
                manifest = json.loads(tf.extractfile("package/package.json").read())
            self.assertEqual(names, ["package/README.md", "package/index.js", "package/package.json",
                                     "package/test/fixture/package.json"])
            self.assertNotIn("_resolved", manifest)
            self.assertEqual(manifest["dependencies"], {"tiny": "^2.0.0"})

            jobs, unrouted = importers.import_folder([f.relpath for f in files], self.pypi, self.npm, self.admin,
                                                     after="move", root=root)
            [job] = jobs
            self.assertEqual((job.imported, job.skipped, job.failed), (3, 0, 0), job.log)
            self.assertIn("left in place", job.log)
            self.assertTrue(os.path.isdir(pad))                        # folders are never moved
            pkg = Package.objects.get(repository=self.npm, name="left-pad")
            self.assertEqual(pkg.latest_version().version, "1.3.0")
            self.assertEqual(pkg.versions.get().files.get().filename, "left-pad-1.3.0.tgz")
            self.assertTrue(Package.objects.filter(repository=self.npm, name="@acme/util").exists())
            # served to npm like any other package
            r = self.client.get("/node/npm/left-pad", HTTP_AUTHORIZATION=basic(self.alice_read))
            self.assertEqual(r.json()["dist-tags"]["latest"], "1.3.0")
            # a second scan marks them present and a second import skips them
            files, _ = importers.scan_import_dir(root, self.pypi, self.npm)
            self.assertTrue(all(f.present for f in files))
            [job] = importers.import_folder([f.relpath for f in files], self.pypi, self.npm, self.admin, root=root)[0]
            self.assertEqual((job.imported, job.skipped), (0, 3))

    def test_management_command_on_node_modules(self):
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as root:
            nm = self.make_tree(root)
            out = io.StringIO()
            call_command("import_packages", "--dir", nm, "--list", stdout=out)
            self.assertIn("folder", out.getvalue())
            self.assertIn("(@acme/util 0.2.0)", out.getvalue())
            self.assertIn("3 found, 3 new", out.getvalue())
            out = io.StringIO()
            call_command("import_packages", "--dir", nm, stdout=out)
            self.assertIn("3 imported, 0 skipped, 0 failed", out.getvalue())


class ImportProgressTests(HubTestCase):
    write = InstalledNpmImportTests.write
    make_tree = InstalledNpmImportTests.make_tree

    def test_status_endpoint_and_job_page(self):
        from registry import importers
        from registry.models import ImportJob
        with tempfile.TemporaryDirectory() as root:
            self.make_tree(root)
            rels = [f.relpath for f in importers.scan_import_dir(root)[0]]
            plan, _ = importers.plan_folder_import(rels, self.pypi, self.npm, self.admin, root=root)
            [(job, _)] = plan
            self.client.force_login(self.admin)
            d = self.client.get(reverse("console:import_job_status", args=[job.pk])).json()
            self.assertEqual((d["running"], d["total"], d["done"], d["percent"]), (True, 3, 0, 0))
            r = self.client.get(reverse("console:import_job", args=[job.pk]))
            self.assertContains(r, 'data-running="1"')
            self.assertContains(r, "Importing… 0%")
            seen = []
            importers.run_plan(plan, self.admin, root=root,
                               progress=lambda j, n, status, rel, msg: seen.append((n, j.total, status, rel)))
            self.assertEqual([x[:3] for x in seen], [(1, 3, "ok"), (2, 3, "ok"), (3, 3, "ok")])
            d = self.client.get(reverse("console:import_job_status", args=[job.pk])).json()
            self.assertEqual((d["running"], d["status"], d["done"], d["percent"], d["current"]),
                             (False, "done", 3, 100, ""))
            self.assertIn("OK      app/node_modules/left-pad/", d["log"])
            self.assertContains(self.client.get(reverse("console:import_job", args=[job.pk])), 'data-running="0"')
            # staff only
            self.client.force_login(self.alice)
            self.assertEqual(self.client.get(reverse("console:import_job_status", args=[job.pk])).status_code, 403)
            # a job left "running" by a restarted server shows as stalled
            from django.utils import timezone
            from datetime import timedelta
            ImportJob.objects.filter(pk=job.pk).update(status="running", updated_at=timezone.now() - timedelta(hours=1))
            self.client.force_login(self.admin)
            self.assertTrue(self.client.get(reverse("console:import_job_status", args=[job.pk])).json()["stalled"])

    def test_crash_marks_job_failed(self):
        from unittest import mock
        from registry import importers
        with tempfile.TemporaryDirectory() as root:
            self.make_tree(root)
            rels = [f.relpath for f in importers.scan_import_dir(root)[0]]
            plan, _ = importers.plan_folder_import(rels, self.pypi, self.npm, self.admin, root=root)
            with mock.patch.object(importers, "import_npm_folder", side_effect=RuntimeError("disk gone")):
                [job] = importers.run_plan(plan, self.admin, root=root)
            self.assertEqual((job.status, job.failed), ("failed", 3))
            self.assertIn("the import stopped: RuntimeError: disk gone", job.log)

    def test_command_prints_progress(self):
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as root:
            nm = self.make_tree(root)
            out = io.StringIO()
            call_command("import_packages", "--dir", nm, stdout=out)
            text = out.getvalue()
            self.assertIn("Scanning", text)
            self.assertIn("Importing 3 items into npm", text)
            self.assertIn("[1/3  33%] OK", text)
            self.assertIn("[3/3 100%] OK", text)


@override_settings(MEDIA_ROOT=TMP_MEDIA, IMPORT_BACKGROUND=True)
class BackgroundImportTests(TransactionTestCase):
    """The console starts folder imports in a thread and the job page polls their progress."""

    def test_folder_import_runs_in_background(self):
        import os
        import time
        from registry.models import ImportJob
        admin = User.objects.create_superuser("bgadmin", "bg-pass-123", name="BG", phone="1")
        npm = Repository.objects.create(slug="bgnpm", name="BG npm", ecosystem="node")
        with tempfile.TemporaryDirectory() as root:
            helper = InstalledNpmImportTests("test_scan_pack_and_import")
            helper.make_tree(root)
            self.client.force_login(admin)
            with override_settings(HUB_IMPORT_DIR=root):
                r = self.client.post(reverse("console:import_folder"), {
                    "python_repository": "", "node_repository": npm.pk, "after": "keep", "all": "1"})
            job = ImportJob.objects.get()
            self.assertRedirects(r, reverse("console:import_job", args=[job.pk]), fetch_redirect_response=False)
            deadline = time.time() + 30
            while time.time() < deadline:
                d = self.client.get(reverse("console:import_job_status", args=[job.pk])).json()
                if not d["running"]:
                    break
                time.sleep(0.2)
            self.assertEqual((d["status"], d["imported"], d["total"]), ("done", 3, 3), d["log"])
            self.assertEqual(Package.objects.filter(repository=npm).count(), 3)
            self.assertTrue(os.path.isdir(os.path.join(root, "app", "node_modules", "left-pad")))


class ManyFilesUploadTests(HubTestCase):
    def test_admin_upload_of_many_files(self):
        from registry.models import ImportJob
        self.client.force_login(self.admin)
        files = []
        for i in range(150):
            fn, data = make_wheel("many_pkg", f"1.0.{i}", ())
            files.append(SimpleUploadedFile(fn, data, "application/zip"))
        r = self.client.post(reverse("console:import"), {"file-repository": self.pypi.pk, "files": files})
        self.assertEqual(r.status_code, 302, r.content[:300])
        job = ImportJob.objects.get(source="upload")
        self.assertEqual((job.imported, job.failed), (150, 0), job.log[-500:])

    def test_import_folder_with_many_selected(self):
        import os
        self.client.force_login(self.admin)
        with tempfile.TemporaryDirectory() as root:
            names = []
            for i in range(1200):
                name = f"missing-{i}.whl"   # not real files: only the request size matters here
                names.append(name)
            with override_settings(HUB_IMPORT_DIR=root):
                r = self.client.post(reverse("console:import_folder"), {
                    "python_repository": self.pypi.pk, "node_repository": self.npm.pk, "after": "keep",
                    "files": names})
            self.assertNotEqual(r.status_code, 400)

    def test_batched_upload_adds_to_one_job(self):
        from registry.models import ImportJob
        self.client.force_login(self.admin)
        url = reverse("console:import")
        hdr = {"HTTP_X_UPLOAD_BATCH": "1"}

        def batch(start, extra):
            files = [SimpleUploadedFile(*make_wheel("batch_pkg", f"2.0.{i}", ())[:2], "application/zip")
                     for i in range(start, start + 3)]
            return self.client.post(url, {"file-repository": self.pypi.pk, "files": files, "total": "9", **extra}, **hdr)

        first = batch(0, {}).json()
        job = ImportJob.objects.get(pk=first["job"])
        self.assertEqual((job.status, job.total, job.imported), ("running", 9, 3))
        self.assertEqual(self.client.get(reverse("console:import_job_status", args=[job.pk])).json()["percent"], 33)
        batch(3, {"job": job.pk})
        last = batch(6, {"job": job.pk, "last": "1"}).json()
        self.assertEqual((last["status"], last["imported"], last["url"]), ("done", 9, f"/manage/import/{job.pk}/"))
        self.assertEqual(ImportJob.objects.filter(source="upload").count(), 1)
        # a finished job, or somebody else's, can't be added to
        self.assertEqual(batch(9, {"job": job.pk}).status_code, 404)
        self.assertEqual(self.client.post(url, {"file-repository": self.pypi.pk}, **hdr).status_code, 400)
        r = self.client.get(url)
        self.assertContains(r, "data-batch-upload")
        self.assertContains(r, "js/npm-pack.js")
        self.assertContains(r, "data-npm-folder")

    def test_import_folder_selection_as_one_field(self):
        import os
        self.client.force_login(self.admin)
        with tempfile.TemporaryDirectory() as root:
            fn, data = make_wheel("listed_pkg", "1.0.0", ())
            with open(os.path.join(root, fn), "wb") as fh:
                fh.write(data)
            names = [fn] + [f"missing-{i}.whl" for i in range(5000)]
            with override_settings(HUB_IMPORT_DIR=root):
                r = self.client.post(reverse("console:import_folder"), {
                    "python_repository": self.pypi.pk, "node_repository": self.npm.pk, "after": "keep",
                    "files_list": "\n".join(names)})
            self.assertEqual(r.status_code, 302)
            self.assertTrue(Package.objects.filter(repository=self.pypi, name="listed_pkg").exists())


def npm_tgz_from(manifest):
    data = json.dumps(manifest).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class SemverTests(TestCase):
    def test_ranges(self):
        from registry.semver import satisfies, split_alias
        cases = [("1.4.2", "^1.2.0", True), ("2.0.0", "^1.2.0", False), ("0.2.5", "^0.2.3", True),
                 ("0.3.0", "^0.2.3", False), ("0.0.4", "^0.0.3", False), ("1.2.9", "~1.2.3", True),
                 ("1.3.0", "~1.2.3", False), ("2.0.0", "1.x", False), ("3.1.0", "1.x || >=3", True),
                 ("2.0.0", ">=1.2.7 <2.0.0", False), ("1.3.0-beta.1", "^1.2.0", False),
                 ("1.3.0-beta.2", ">=1.3.0-beta.1", True), ("2.3.4", "1.2 - 2.3.4", True),
                 ("2.9.0", ">= 2.1.2 < 3.0.0", True), ("19.0.0", "^18.0.0 || ^20.0.0 || >=22.0.0", False),
                 ("1.0.0", "*", True), ("1.0.0", "github:user/repo", None), ("1.0.0", "latest", None)]
        for version, spec, expected in cases:
            self.assertEqual(satisfies(version, spec), expected, f"{version} {spec}")
        self.assertEqual(split_alias("sw", "npm:string-width@^4.2.0"), ("string-width", "^4.2.0"))


class MissingDependencyTests(HubTestCase):
    NPM_UA = "npm/11.6.0 node/v22.11.0 linux x64 workspaces/false"

    def add_npm(self, manifest):
        from registry import importers
        from registry.models import ImportJob
        job = ImportJob.objects.create(source="upload", repository=self.npm, created_by=self.admin)
        f = SimpleUploadedFile(f"{manifest['name'].replace('/', '-')}-{manifest['version']}.tgz", npm_tgz_from(manifest))
        importers.run_upload_import(job, [f], self.admin)
        self.assertEqual(job.imported, 1, job.log)

    def add_py(self, name, version, requires):
        from registry import importers
        from registry.models import ImportJob
        job = ImportJob.objects.create(source="upload", repository=self.pypi, created_by=self.admin)
        fn, data = make_wheel(name, version, requires)
        importers.run_upload_import(job, [SimpleUploadedFile(fn, data)], self.admin)
        self.assertEqual(job.imported, 1, job.log)

    def setUp(self):
        super().setUp()
        self.add_npm({"name": "tiny-lib", "version": "1.4.0"})
        self.add_npm({"name": "esbuild-like", "version": "0.25.1",
                      "optionalDependencies": {"@eb/win32-x64": "0.25.1", "@eb/linux-x64": "0.25.1",
                                               "@eb/darwin-arm64": "0.25.1", "@eb/freebsd-x64": "0.25.1"}})
        self.add_npm({"name": "@eb/win32-x64", "version": "0.25.1"})
        self.add_npm({"name": "app-lib", "version": "2.0.0",
                      "dependencies": {"tiny-lib": "^1.2.0", "gone-lib": "^3.0.0", "old-lib": "npm:tiny-lib@^2.0.0",
                                       "git-lib": "github:user/repo", "esbuild-like": "^0.25.0"},
                      "peerDependencies": {"react": "^18"}})
        self.add_py("needs_stuff", "1.0.0", ("demo_hosted>=1.0", "absent-pkg>=2", 'tomli>=1; python_version < "3.11"',
                                             'coverage[toml]>=7; extra == "test"', "demo-hosted<0.5"))
        self.add_py("demo_hosted", "1.2.0", ())

    def test_report(self):
        from registry import missing
        rows = {(r.repository.slug, r.name): r for r in missing.report([self.pypi, self.npm])}
        self.assertEqual(set(rows), {("npm", "gone-lib"), ("npm", "tiny-lib"), ("pypi", "absent-pkg"),
                                     ("pypi", "demo-hosted"), ("pypi", "tomli")})
        self.assertEqual(rows[("npm", "gone-lib")].status, missing.ABSENT)
        # the alias asks for tiny-lib ^2, but only 1.4.0 is hosted
        self.assertEqual(rows[("npm", "tiny-lib")].status, missing.NO_MATCH)
        self.assertEqual(rows[("npm", "tiny-lib")].hosted_versions, ["1.4.0"])
        self.assertEqual(rows[("pypi", "demo-hosted")].status, missing.NO_MATCH)       # needs <0.5
        self.assertTrue(rows[("pypi", "tomli")].conditional)
        self.assertEqual(rows[("pypi", "tomli")].conditions, ['python_version < "3.11"'])
        self.assertFalse(rows[("pypi", "absent-pkg")].conditional)
        self.assertEqual(list(rows)[-1], ("pypi", "tomli"))  # conditional ones come last
        # optional and peer dependencies only when asked for
        names = {r.name for r in missing.report([self.pypi, self.npm], kinds=["runtime", "optional", "peer"])}
        self.assertTrue({"coverage", "react", "@eb/linux-x64", "@eb/darwin-arm64", "@eb/freebsd-x64"} <= names)
        cov = next(r for r in missing.report([self.pypi], kinds=["optional"]) if r.name == "coverage")
        self.assertEqual(cov.fetch_spec, "coverage[toml]>=7")
        self.assertEqual(rows[("npm", "gone-lib")].fetch_spec, "gone-lib@^3.0.0")

    def test_platform_builds(self):
        from registry import missing
        self.assertEqual(missing.platform_of("@rollup/rollup-linux-x64-musl"), ("linux-x64", "musl"))
        self.assertEqual(missing.platform_of("@esbuild/win32-arm64"), ("win32-arm64", ""))
        self.assertEqual(missing.platform_of("fsevents"), ("darwin-any", ""))
        self.assertIsNone(missing.platform_of("left-pad"))
        [row] = missing.platform_builds([self.npm])
        self.assertEqual((row.package, row.other_hosted, row.other_total), ("esbuild-like", 0, 1))
        cells = dict(row.cell_list)
        self.assertEqual(cells["win32-x64"], [("win32-x64", True, "@eb/win32-x64")])
        self.assertEqual(cells["linux-x64"], [("linux-x64", False, "@eb/linux-x64")])
        self.assertEqual(cells["linux-arm64"], [])

    def test_requests_are_recorded(self):
        from registry.models import MissingRequest
        auth = {"HTTP_AUTHORIZATION": basic(self.alice_read)}
        for _ in range(2):
            r = self.client.get("/node/npm/@eb%2flinux-x64", HTTP_USER_AGENT=self.NPM_UA, **auth)
            self.assertEqual(r.status_code, 404)
        self.client.get("/node/npm/scraped-thing", HTTP_USER_AGENT="curl/8.0", **auth)    # not a package manager
        self.client.get("/node/npm/tiny-lib", HTTP_USER_AGENT=self.NPM_UA, **auth)          # hosted
        pip_ua = 'pip/25.0 {"installer":{"name":"pip","version":"25.0"},"python":"3.12.0"}'
        self.client.get("/python/pypi/simple/absent-pkg/", HTTP_USER_AGENT=pip_ua, **auth)
        reqs = {(q.repository.slug, q.name): q.count for q in MissingRequest.objects.all()}
        self.assertEqual(reqs, {("npm", "@eb/linux-x64"): 2, ("pypi", "absent-pkg"): 1})

        # the console page
        self.client.force_login(self.admin)
        r = self.client.get(reverse("console:missing"))
        self.assertContains(r, "gone-lib")
        self.assertContains(r, "platform build · linux-x64")
        self.assertEqual(r.context["requested_total"], 2)
        self.assertEqual(r.context["absent"], 3)
        r = self.client.get(reverse("console:missing") + "?repo=npm&optional=1&format=fetch")
        self.assertTrue(r.content.decode().startswith('python hub_import.py fetch npm '))
        self.assertIn('"gone-lib@^3.0.0"', r.content.decode())
        self.assertIn('"@eb/linux-x64@0.25.1"', r.content.decode())
        r = self.client.get(reverse("console:missing") + "?format=csv")
        self.assertIn("npm,gone-lib,absent,^3.0.0", r.content.decode())
        # a request leaves the list once the package is imported
        self.add_npm({"name": "@eb/linux-x64", "version": "0.25.1"})
        self.assertEqual(self.client.get(reverse("console:missing")).context["requested_total"], 1)
        self.client.post(reverse("console:missing"), {"action": "clear_requests"})
        self.assertFalse(MissingRequest.objects.exists())
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("console:missing")).status_code, 403)


class MultiFileUploadPageTests(HubTestCase):
    def files(self):
        out = []
        for i in range(3):
            fn, data = make_wheel("multi_pkg", f"1.0.{i}", ())
            out.append(SimpleUploadedFile(fn, data))
        return out

    def test_signed_out_is_sent_to_login(self):
        res = self.client.post("/upload/", {"repository": self.pypi.pk, "file": self.files()},
                               HTTP_X_UPLOAD_BATCH="1")
        self.assertEqual(res.status_code, 302)
        self.assertIn("login", res["Location"])

    def test_page_allows_many_files(self):
        self.client.force_login(self.alice)
        r = self.client.get("/upload/")
        self.assertContains(r, 'name="file" multiple')
        self.assertContains(r, "data-file-upload")

    def test_many_files_without_script(self):
        self.client.force_login(self.alice)
        bad = SimpleUploadedFile("left-pad-1.0.0.tgz", make_npm_tgz()[1])    # an npm file sent to a Python repository
        r = self.client.post("/upload/", {"repository": self.pypi.pk, "file": self.files() + [bad]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.context["uploaded"], r.context["failed"]), (3, 1))
        self.assertContains(r, "3 uploaded, 1 failed")
        self.assertEqual(Package.objects.get(normalized_name="multi-pkg").versions.count(), 3)

    def test_one_file_per_request_with_script(self):
        self.client.force_login(self.alice)
        for f in self.files():
            r = self.client.post("/upload/", {"repository": self.pypi.pk, "file": f}, HTTP_X_UPLOAD_BATCH="1")
            [res] = r.json()["results"]
            self.assertTrue(res["ok"], res)
            self.assertIn("/v/1.0.", res["url"])
        f = self.files()[0]   # already uploaded
        [res] = self.client.post("/upload/", {"repository": self.pypi.pk, "file": f}, HTTP_X_UPLOAD_BATCH="1").json()["results"]
        self.assertFalse(res["ok"])
        self.assertEqual(self.client.post("/upload/", {"repository": self.pypi.pk}, HTTP_X_UPLOAD_BATCH="1").status_code, 400)

    def batched(self, repo, name, data):
        r = self.client.post("/upload/", {"repository": repo.pk, "file": SimpleUploadedFile(name, data)},
                             HTTP_X_UPLOAD_BATCH="1")
        return r.json()["results"][0]

    def test_page_offers_installed_npm_folder(self):
        self.client.force_login(self.alice)
        r = self.client.get("/upload/")
        self.assertContains(r, "data-npm-folder")
        self.assertContains(r, "webkitdirectory")
        self.assertContains(r, "js/npm-pack.js")

    def test_already_on_the_hub_is_not_a_failure(self):
        # alice uploads a package; bob uploads the same installed version from his node_modules
        _, tgz = make_npm_tgz("shared-dep", "2.0.0")
        self.client.force_login(self.alice)
        self.assertTrue(self.batched(self.npm, "shared-dep-2.0.0.tgz", tgz)["ok"])
        self.client.force_login(self.bob)
        res = self.batched(self.npm, "shared-dep-2.0.0.tgz", tgz)
        self.assertFalse(res["ok"])
        self.assertTrue(res["duplicate"], res)            # not "you are not a maintainer"
        # a new version of alice's package is kept for approval (see NonMaintainerUploadTests)
        res = self.batched(self.npm, "shared-dep-2.1.0.tgz", make_npm_tgz("shared-dep", "2.1.0")[1])
        self.assertTrue(res["ok"] and res["pending"], res)
        # without the script: counted apart from failures
        r = self.client.post("/upload/", {"repository": self.npm.pk, "file": [
            SimpleUploadedFile("shared-dep-2.0.0.tgz", tgz), SimpleUploadedFile("bob-own-1.0.0.tgz", make_npm_tgz("bob-own")[1])]})
        self.assertEqual((r.context["uploaded"], r.context["already"], r.context["failed"]), (1, 1, 0))
        self.assertContains(r, "1 uploaded, 1 already on the hub")

    def test_private_repository_contents_stay_private(self):
        repo = Repository.objects.create(name="Secret npm", slug="secret-npm", ecosystem="node", is_private=True,
                                         open_publishing=False)
        RepositoryMember.objects.create(repository=repo, user=self.alice, role="write")
        _, tgz = make_npm_tgz("hidden-pkg", "1.0.0")
        self.client.force_login(self.alice)
        self.assertTrue(self.batched(repo, "hidden-pkg-1.0.0.tgz", tgz)["ok"])
        # bob can't see the repository: he is told he may not publish, not that the version exists
        from registry.services import PublishError, import_npm_tarball
        from tokens.auth import Identity
        with self.assertRaises(PublishError) as ctx:
            import_npm_tarball(repo, io.BytesIO(tgz), Identity(user=self.bob), filename="hidden-pkg-1.0.0.tgz")
        self.assertFalse(ctx.exception.duplicate)
        self.assertNotIn("previously published", ctx.exception.message)

    def test_docs_and_faq_explain_installed_npm_upload(self):
        from core.faq_defaults import DEFAULT_FAQ
        r = self.client.get("/docs/")
        self.assertContains(r, 'id="installed-node"')
        self.assertContains(r, "Or installed npm packages")
        self.assertTrue(any("node_modules" in q for _, q, _ in DEFAULT_FAQ))


class NonMaintainerUploadTests(HubTestCase):
    """A new version of someone else's package, uploaded on the Upload page, waits for an administrator."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.alice)
        self.upload(self.npm, "cookie-1.1.1.tgz", make_npm_tgz("cookie", "1.1.1")[1])
        self.client.force_login(self.bob)

    def upload(self, repo, name, data):
        r = self.client.post("/upload/", {"repository": repo.pk, "file": SimpleUploadedFile(name, data)},
                             HTTP_X_UPLOAD_BATCH="1")
        return r.json()["results"][0]

    def test_kept_for_approval_then_approved(self):
        res = self.upload(self.npm, "cookie-0.7.2.tgz", make_npm_tgz("cookie", "0.7.2")[1])
        self.assertTrue(res["ok"] and res["pending"], res)
        self.assertIn("not a maintainer", res["message"])
        package = Package.objects.get(repository=self.npm, normalized_name="cookie")
        v = package.versions.get(version="0.7.2")
        self.assertFalse(v.approved)
        self.assertEqual(v.uploaded_by, self.bob)
        self.assertFalse(package.is_maintainer(self.bob))           # uploading doesn't make bob a maintainer
        # npm can't see it yet; bob can see his upload on the site, others can't
        doc = self.client.get("/node/npm/cookie").json()
        self.assertEqual(list(doc["versions"]), ["1.1.1"])
        self.assertEqual(self.client.get(res["url"]).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(res["url"]).status_code, 404)
        # the administrator sees why it waits, and approves it
        self.client.force_login(self.admin)
        r = self.client.get("/manage/approvals/")
        self.assertContains(r, "not a maintainer")
        self.client.post("/manage/approvals/", {"action": "approve", "ids": [v.pk]})
        doc = self.client.get("/node/npm/cookie").json()
        self.assertEqual(sorted(doc["versions"]), ["0.7.2", "1.1.1"])
        self.assertEqual(doc["dist-tags"]["latest"], "1.1.1")

    def test_rejected_version_is_deleted(self):
        self.upload(self.npm, "cookie-0.7.2.tgz", make_npm_tgz("cookie", "0.7.2")[1])
        v = PackageVersion.objects.get(package__normalized_name="cookie", version="0.7.2")
        self.client.force_login(self.admin)
        self.client.post("/manage/approvals/", {"action": "reject", "ids": [v.pk]})
        package = Package.objects.get(repository=self.npm, normalized_name="cookie")
        self.assertEqual([x.version for x in package.versions.all()], ["1.1.1"])

    def test_api_publish_is_still_refused(self):
        manifest, tgz = make_npm_tgz("cookie", "0.6.0")
        self.assertEqual(self.npm_publish(self.bob_publish, manifest, tgz).status_code, 403)
        fn, data = make_wheel("alice-lib", "1.0.0")
        self.assertEqual(self.twine_upload(self.alice_publish, fn, data).status_code, 200)
        fn, data = make_wheel("alice-lib", "1.1.0")
        self.assertEqual(self.twine_upload(self.bob_publish, fn, data).status_code, 403)

    def test_no_files_added_to_an_existing_version(self):
        self.client.force_login(self.alice)
        fn, data = make_wheel("alice-lib", "1.0.0")
        self.assertTrue(self.upload(self.pypi, fn, data)["ok"])
        self.client.force_login(self.bob)
        res = self.upload(self.pypi, "alice_lib-1.0.0.tar.gz", make_sdist("alice-lib", "1.0.0")[1])
        self.assertFalse(res["ok"])
        self.assertIn("not a maintainer", res["message"])
        self.assertEqual(PackageFile.objects.filter(version__package__normalized_name="alice-lib").count(), 1)

    def test_closed_repository_stays_closed(self):
        repo = Repository.objects.create(name="Team npm", slug="team-npm", ecosystem="node", open_publishing=False)
        RepositoryMember.objects.create(repository=repo, user=self.alice, role="write")
        RepositoryMember.objects.create(repository=repo, user=self.bob, role="read")
        self.client.force_login(self.alice)
        self.assertTrue(self.upload(repo, "team-1.0.0.tgz", make_npm_tgz("team", "1.0.0")[1])["ok"])
        self.client.force_login(self.bob)
        res = self.upload(repo, "team-1.1.0.tgz", make_npm_tgz("team", "1.1.0")[1])
        self.assertFalse(res["ok"])
        self.assertFalse(PackageVersion.objects.filter(package__normalized_name="team", version="1.1.0").exists())

    def test_npm_files_follow_the_approval_policy(self):
        SiteSettings.objects.filter(pk=SiteSettings.get().pk).update(upload_approval=SiteSettings.APPROVAL_ALL)
        cache.clear()
        res = self.upload(self.npm, "bob-tool-1.0.0.tgz", make_npm_tgz("bob-tool", "1.0.0")[1])
        self.assertTrue(res["ok"] and res["pending"], res)


class LanguageTests(HubTestCase):
    """English and Russian from locale/ru/LC_MESSAGES/django.po; an administrator picks the site language."""

    def set_language(self, code):
        s = SiteSettings.get()
        s.language = code
        s.save()
        cache.clear()

    def test_english_by_default(self):
        r = self.client.get("/")
        self.assertContains(r, '<html lang="en">')
        self.assertContains(r, "All packages")
        self.assertEqual(r["Content-Language"], "en")

    def test_russian_site(self):
        self.set_language("ru")
        r = self.client.get("/")
        self.assertContains(r, '<html lang="ru">')
        self.assertContains(r, "Все пакеты")
        self.assertNotContains(r, ">All packages<")
        self.assertEqual(r["Content-Language"], "ru")
        # the scripts get their strings too
        self.assertContains(r, 'id="hub-i18n"')
        data = json.loads(r.content.decode().split('id="hub-i18n" type="application/json">')[1].split("</script>")[0])
        self.assertEqual(data["Copied"], "Скопировано")
        self.assertEqual(json.loads(self.client.get("/", HTTP_ACCEPT_LANGUAGE="en").content.decode()
                                    .split('type="application/json">')[1].split("</script>")[0])["Done"], "Готово")
        # flash messages, form labels and the default FAQ
        self.client.force_login(self.alice)
        self.assertContains(self.client.get("/accounts/profile/"), "Номер телефона")
        self.assertContains(self.client.get("/faq/"), "Что такое этот хаб?")

    def test_error_messages_follow_the_site_language(self):
        self.set_language("ru")
        r = self.twine_upload(self.alice_read, *make_wheel())
        self.assertEqual(r.status_code, 403)
        self.assertIn("У этого API-ключа только область 'read'.", r.content.decode())
        self.assertEqual(r["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(r.reason_phrase, "Forbidden")     # the status line only carries Latin-1

    def test_language_does_not_leak_between_requests(self):
        self.set_language("ru")
        self.client.get("/")
        from django.utils import translation
        self.assertEqual(translation.get_language(), "en")

    def test_only_admin_changes_language(self):
        self.assertFalse(self.client.get("/i18n/setlang/").status_code == 200)
        self.client.force_login(self.alice)
        self.assertNotEqual(self.client.get(reverse("console:settings")).status_code, 200)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("console:settings")), 'name="language"')
        from console.forms import SiteSettingsForm
        form = SiteSettingsForm(instance=SiteSettings.get())
        data = {k: v for k, v in form.initial.items() if v is not None and not isinstance(v, bool)}
        data.update({k: "on" for k, v in form.initial.items() if v is True})
        data["allowed_clients"] = form.initial["allowed_clients"]
        data["language"] = "ru"
        r = self.client.post(reverse("console:settings"), data, follow=True)
        self.assertContains(r, "Настройки сохранены.")          # the message is already in the new language
        self.assertContains(self.client.get("/"), "Все пакеты")

    def test_default_block_message_is_translated(self):
        self.set_language("ru")
        s = SiteSettings.get()
        s.global_download_block = True
        s.save()
        cache.clear()
        self.assertContains(self.client.get("/"), "Скачивание временно отключено администраторами.")
        s.download_block_message = "Back on Monday."
        s.save()
        cache.clear()
        self.assertContains(self.client.get("/"), "Back on Monday.")

    def test_catalog_is_complete(self):
        from django.core.management import call_command
        call_command("makepo", "--check", stdout=io.StringIO())   # raises CommandError when out of date

    def test_translations_keep_placeholders(self):
        import re
        from collections import Counter
        from django.conf import settings
        from core import i18n
        _, entries = i18n.read_po(settings.LOCALE_PATHS[0] / "ru" / "LC_MESSAGES" / i18n.PO_NAME)
        ph = re.compile(r"%\(\w+\)[sdr]|%%|\{\w+\}|</?[a-z]+\b")
        for e in entries:
            if e.obsolete:
                continue
            want = {e.msgid: Counter(ph.findall(e.msgid)), e.plural: Counter(ph.findall(e.plural or ""))}
            for text in (e.plurals if e.plural else [e.msgstr]):
                self.assertIn(Counter(ph.findall(text)), list(want.values()), f"{e.msgid!r} -> {text!r}")

    def test_po_round_trip_and_compile(self):
        from core import i18n
        with tempfile.TemporaryDirectory() as d:
            po, mo = f"{d}/x.po", f"{d}/x.mo"
            header = i18n.Entry(msgid="", msgstr="Content-Type: text/plain; charset=UTF-8\n"
                                                   "Plural-Forms: " + i18n.PLURAL_FORMS["ru"] + "\n")
            entries = [i18n.Entry(msgid='Say "hi"\nnow', msgstr="Скажи «привет»\nсейчас"),
                       i18n.Entry(msgid="%(n)d file", plural="%(n)d files", plurals=["%(n)d файл", "%(n)d файла", "%(n)d файлов"])]
            i18n.write_po(po, header, entries)
            _, back = i18n.read_po(po)
            self.assertEqual([(e.msgid, e.msgstr, e.plurals) for e in back], [(e.msgid, e.msgstr, e.plurals) for e in entries])
            i18n.compile_po(po, mo)
            import gettext as gt
            with open(mo, "rb") as f:
                cat = gt.GNUTranslations(f)
            self.assertEqual(cat.gettext('Say "hi"\nnow'), "Скажи «привет»\nсейчас")
            self.assertEqual([cat.ngettext("%(n)d file", "%(n)d files", n) % {"n": n} for n in (1, 3, 5, 21)],
                             ["1 файл", "3 файла", "5 файлов", "21 файл"])


class ProfilePackagesPaginationTests(HubTestCase):
    def setUp(self):
        super().setUp()
        for i in range(25):
            p = Package.objects.create(repository=self.pypi, name=f"pkg{i:02d}", normalized_name=f"pkg{i:02d}")
            p.maintainers.create(user=self.alice, role=PackageMaintainer.ROLE_OWNER)
            p.versions.create(version="1.0", approved=True)

    def test_public_profile_pages(self):
        r = self.client.get("/accounts/u/alice/")
        self.assertEqual(r.context["packages"].paginator.count, 25)
        self.assertEqual(len(r.context["packages"].object_list), 20)
        self.assertContains(r, "?pkg=2#packages")
        r = self.client.get("/accounts/u/alice/?pkg=2")
        self.assertEqual(len(r.context["packages"].object_list), 5)

    def test_admin_user_page_pages(self):
        self.client.force_login(self.admin)
        url = reverse("console:user_detail", args=[self.alice.pk])
        r = self.client.get(url)
        self.assertEqual(len(r.context["packages"].object_list), 15)
        self.assertContains(r, "?pkg=2#packages")
        r = self.client.get(url + "?pkg=2")
        self.assertEqual(len(r.context["packages"].object_list), 10)
        self.assertContains(r, "pkg24")
