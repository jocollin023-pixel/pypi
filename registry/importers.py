"""Import packages into a repository from uploaded files or from upstream registries (pypi.org / npmjs)."""
import hashlib
import json
import os
import tempfile
import urllib.parse
import urllib.request

from django.utils import timezone

from tokens.auth import Identity

from .metadata import python_file_kind
from .models import ImportJob, Package, PackageFile, normalize_name
from .services import PublishError, import_npm_tarball, publish_python_file, store_npm_version
from .versioning import latest

PYPI_UPSTREAM = os.environ.get("HUB_PYPI_UPSTREAM", "https://pypi.org").rstrip("/")
NPM_UPSTREAM = os.environ.get("HUB_NPM_UPSTREAM", "https://registry.npmjs.org").rstrip("/")
USER_AGENT = "py-node-hub-importer/1.0"
TIMEOUT = 60


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _download(url, max_bytes=1024 * 1024 * 1024):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    tmp = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
    total = 0
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        for chunk in iter(lambda: resp.read(1024 * 1024), b""):
            total += len(chunk)
            if total > max_bytes:
                raise PublishError("Upstream file too large")
            tmp.write(chunk)
    tmp.seek(0)
    return tmp


def _sha256(fileobj):
    fileobj.seek(0)
    h = hashlib.sha256()
    for chunk in iter(lambda: fileobj.read(1024 * 1024), b""):
        h.update(chunk)
    fileobj.seek(0)
    return h.hexdigest()


def parse_spec(line, ecosystem):
    """'requests==2.31.0' / 'lodash@4.17.21' / '@types/node@20.1.0' -> (name, version|None)"""
    line = line.strip()
    if ecosystem == "python":
        if "==" in line:
            name, ver = line.split("==", 1)
            return name.strip(), ver.strip()
        return line, None
    at = line.rfind("@")
    if at > 0:
        return line[:at], line[at + 1:]
    return line, None


def _finish(job):
    job.finished_at = timezone.now()
    if job.failed and (job.imported or job.skipped):
        job.status = ImportJob.STATUS_PARTIAL
    elif job.failed:
        job.status = ImportJob.STATUS_FAILED
    else:
        job.status = ImportJob.STATUS_DONE
    job.save()
    return job


def run_upload_import(job, files, user, request=None):
    identity = Identity(user=user)
    repo = job.repository
    for f in files:
        try:
            if repo.is_python:
                publish_python_file(repo, f, f.name, identity, request=request, source="import")
            else:
                if not f.name.endswith(".tgz"):
                    raise PublishError("Only .tgz tarballs can be imported into an npm repository.")
                import_npm_tarball(repo, f, identity, request=request)
            job.imported += 1
            job.write(f"OK      {f.name}")
        except PublishError as exc:
            if "already" in exc.message.lower() or "previously published" in exc.message:
                job.skipped += 1
                job.write(f"SKIP    {f.name}: {exc.message}")
            else:
                job.failed += 1
                job.write(f"FAIL    {f.name}: {exc.message}")
        except Exception as exc:  # noqa: BLE001
            job.failed += 1
            job.write(f"FAIL    {f.name}: {exc}")
    return _finish(job)


def run_pypi_import(job, specs, mode, user, request=None, include_sdist=True, include_wheels=True, max_versions=20):
    identity = Identity(user=user)
    repo = job.repository
    for line in specs:
        name, pinned = parse_spec(line, "python")
        if not name:
            continue
        try:
            quoted = urllib.parse.quote(name)
            if pinned:
                data = _get_json(f"{PYPI_UPSTREAM}/pypi/{quoted}/{urllib.parse.quote(pinned)}/json")
                releases = {pinned: data["urls"]}
            else:
                data = _get_json(f"{PYPI_UPSTREAM}/pypi/{quoted}/json")
                if mode == "all":
                    from .versioning import sort_versions
                    keys = sort_versions(list(data["releases"].keys()), "python", reverse=True)[:max_versions]
                    releases = {k: data["releases"][k] for k in keys}
                else:
                    releases = {data["info"]["version"]: data["urls"]}
        except Exception as exc:  # noqa: BLE001
            job.failed += 1
            job.write(f"FAIL    {name}: cannot fetch upstream metadata ({exc})")
            continue

        for version, files in releases.items():
            for info in files:
                fname = info.get("filename", "")
                kind = python_file_kind(fname)
                if kind is None or info.get("yanked"):
                    continue
                if (kind == "sdist" and not include_sdist) or (kind == "bdist_wheel" and not include_wheels):
                    continue
                if PackageFile.objects.filter(repository=repo, filename=fname).exists():
                    job.skipped += 1
                    job.write(f"SKIP    {fname}: already present")
                    continue
                try:
                    tmp = _download(info["url"])
                    expected = (info.get("digests") or {}).get("sha256")
                    if expected and _sha256(tmp) != expected:
                        raise PublishError("sha256 mismatch with upstream")
                    publish_python_file(repo, tmp, fname, identity, request=request, source="import")
                    job.imported += 1
                    job.write(f"OK      {fname}")
                except PublishError as exc:
                    job.failed += 1
                    job.write(f"FAIL    {fname}: {exc.message}")
                except Exception as exc:  # noqa: BLE001
                    job.failed += 1
                    job.write(f"FAIL    {fname}: {exc}")
        job.save(update_fields=["log", "imported", "skipped", "failed"])
    return _finish(job)


def run_npm_import(job, specs, mode, user, request=None, max_versions=20):
    identity = Identity(user=user)
    repo = job.repository
    for line in specs:
        name, pinned = parse_spec(line, "node")
        if not name:
            continue
        try:
            doc = _get_json(f"{NPM_UPSTREAM}/{urllib.parse.quote(name, safe='@')}")
        except Exception as exc:  # noqa: BLE001
            job.failed += 1
            job.write(f"FAIL    {name}: cannot fetch upstream metadata ({exc})")
            continue
        all_versions = doc.get("versions") or {}
        if pinned:
            pinned = (doc.get("dist-tags") or {}).get(pinned, pinned)
            wanted = [pinned]
        elif mode == "all":
            from .versioning import sort_versions
            wanted = sort_versions(list(all_versions.keys()), "node", reverse=True)[:max_versions]
        else:
            wanted = [(doc.get("dist-tags") or {}).get("latest")]

        for version in wanted:
            manifest = all_versions.get(version)
            if not manifest:
                job.failed += 1
                job.write(f"FAIL    {name}@{version}: version not found upstream")
                continue
            existing = Package.objects.filter(repository=repo, normalized_name=normalize_name("node", name)).first()
            if existing and existing.versions.filter(version=version).exists():
                job.skipped += 1
                job.write(f"SKIP    {name}@{version}: already present")
                continue
            try:
                dist = manifest.get("dist") or {}
                tmp = _download(dist["tarball"])
                data = tmp.read()
                if version == wanted[0] and doc.get("readme") and not manifest.get("readme"):
                    manifest = {**manifest, "readme": doc["readme"]}
                store_npm_version(repo, manifest, data, identity, request=request, source="import",
                                  expected_shasum=dist.get("shasum"), expected_integrity=dist.get("integrity"))
                job.imported += 1
                job.write(f"OK      {name}@{version}")
            except PublishError as exc:
                job.failed += 1
                job.write(f"FAIL    {name}@{version}: {exc.message}")
            except Exception as exc:  # noqa: BLE001
                job.failed += 1
                job.write(f"FAIL    {name}@{version}: {exc}")

        package = Package.objects.filter(repository=repo, normalized_name=normalize_name("node", name)).first()
        if package:
            tags = dict(package.dist_tags or {})
            tags["latest"] = latest([v.version for v in package.versions.all()], "node")
            package.dist_tags = tags
            package.save(update_fields=["dist_tags"])
        job.save(update_fields=["log", "imported", "skipped", "failed"])
    return _finish(job)
