"""Import package files into a repository.

The hub is offline-only: it never contacts pypi.org or npmjs.com. Packages are brought in as files:

* admin browser upload (Admin -> Import packages -> Upload files)
* the server's import folder (HUB_IMPORT_DIR): files copied onto the server are imported straight from
  disk, without an HTTP upload (Admin -> Import packages -> Import folder, or `manage.py import_packages`)
* the standalone tools/hub-import tool, which downloads on a connected machine and pushes over HTTP
"""
import os
import shutil
from dataclasses import dataclass

from django.conf import settings
from django.core.files import File
from django.utils import timezone

from tokens.auth import Identity

from . import filetypes as ft
from .metadata import MetadataError, parse_python_filename, read_npm_tarball
from .models import NODE, PYTHON, ImportJob, Package, PackageFile, normalize_name
from .services import PublishError, import_npm_tarball, publish_python_file
DONE_FOLDER = "_imported"
MAX_SCAN = 5000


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


def import_one(repo, fileobj, name, identity, request=None):
    """Import one file. Returns ("ok" | "skip" | "fail", message).

    The file's type is checked against the repository (see registry.filetypes): a Python file sent to an
    npm repository, or the other way round, fails with a message saying where it belongs.
    """
    try:
        if repo.is_python:
            publish_python_file(repo, fileobj, name, identity, request=request, source="import")
        else:
            import_npm_tarball(repo, fileobj, identity, request=request, filename=name)
        return "ok", ""
    except PublishError as exc:
        if "already" in exc.message.lower() or "previously published" in exc.message:
            return "skip", exc.message
        return "fail", exc.message
    except (MetadataError, OSError) as exc:
        return "fail", str(exc)
    except Exception as exc:  # noqa: BLE001 - one broken file must not stop the batch
        return "fail", f"{type(exc).__name__}: {exc}"


def _record(job, status, name, message):
    if status == "ok":
        job.imported += 1
        job.write(f"OK      {name}")
    elif status == "skip":
        job.skipped += 1
        job.write(f"SKIP    {name}: {message}")
    else:
        job.failed += 1
        job.write(f"FAIL    {name}: {message}")


def run_upload_import(job, files, user, request=None):
    identity = Identity(user=user)
    for f in files:
        status, message = import_one(job.repository, f, f.name, identity, request)
        _record(job, status, f.name, message)
    return _finish(job)


# --------------------------------------------------------------------------- import folder


def import_root():
    return os.path.realpath(str(settings.HUB_IMPORT_DIR))


def detect_path(path):
    """FileType of a file on disk (ambiguous .tar.gz/.tgz archives are opened), or None."""
    return ft.detect(path, path=path)


def resolve_inside(root, relpath):
    """Absolute path of `relpath` under `root`, or None if it escapes the folder (.., symlinks, drives)."""
    path = os.path.realpath(os.path.join(root, relpath))
    try:
        if os.path.commonpath([root, path]) != root:
            return None
    except ValueError:  # different drives on Windows
        return None
    return path


@dataclass
class LocalFile:
    relpath: str
    path: str
    ecosystem: str
    kind: str
    size: int
    name: str = ""       # package name, when it could be read
    version: str = ""
    present: bool = False  # already in the target repository


def scan_import_dir(root=None, python_repo=None, node_repo=None, limit=MAX_SCAN):
    """Package files waiting in the import folder (the _imported archive is skipped)."""
    root = os.path.realpath(root or import_root())
    found = []
    if not os.path.isdir(root):
        return found, False
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != DONE_FOLDER and not d.startswith("."))
        for fn in sorted(filenames):
            if not ft.extension(fn):
                continue
            path = os.path.join(dirpath, fn)
            if resolve_inside(root, os.path.relpath(path, root)) is None:
                continue
            detected = detect_path(path)
            if len(found) >= limit:
                truncated = True
                break
            found.append(LocalFile(relpath=os.path.relpath(path, root).replace("\\", "/"), path=path,
                                   ecosystem=detected.ecosystem, kind=detected.kind,
                                   size=os.path.getsize(path)))
        if truncated:
            break
    _mark_present(found, python_repo, node_repo)
    return found, truncated


def _mark_present(files, python_repo, node_repo):
    py_names = [os.path.basename(f.path) for f in files if f.ecosystem == PYTHON]
    if python_repo is not None and py_names:
        existing = set(PackageFile.objects.filter(repository=python_repo, filename__in=py_names)
                       .values_list("filename", flat=True))
    else:
        existing = set()
    for f in files:
        fn = os.path.basename(f.path)
        try:
            if f.ecosystem == PYTHON:
                f.name, f.version, _ = parse_python_filename(fn)
                f.present = fn in existing
            else:
                with open(f.path, "rb") as fh:
                    manifest = read_npm_tarball(fh)
                f.name, f.version = manifest.get("name", ""), str(manifest.get("version", ""))
                if node_repo is not None and f.name:
                    pkg = Package.objects.filter(repository=node_repo,
                                                 normalized_name=normalize_name(NODE, f.name)).first()
                    f.present = bool(pkg and pkg.versions.filter(version=f.version).exists())
        except (MetadataError, OSError, ValueError):
            pass  # shown without name/version; the import itself reports the problem


def _after_import(path, root, after, stamp):
    """Move a processed file into _imported/<stamp>/ (keeping sub-folders) or delete it."""
    if after == "delete":
        os.remove(path)
    elif after == "move":
        dest = os.path.join(root, DONE_FOLDER, stamp, os.path.relpath(path, root))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(path, dest)


def run_local_import(job, relpaths, user, after="keep", root=None, request=None):
    """Import files from the import folder into job.repository, directly from disk (no HTTP upload).

    `after` decides what happens to a file that was imported or was already present: "keep", "move"
    (to _imported/<date-time>/, keeping sub-folders) or "delete". Failed files are always left in place
    so they can be fixed and retried.
    """
    root = os.path.realpath(root or import_root())
    repo = job.repository
    identity = Identity(user=user)
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    for n, rel in enumerate(relpaths, 1):
        path = resolve_inside(root, rel)
        if path is None or not os.path.isfile(path):
            _record(job, "fail", rel, "not found in the import folder")
            continue
        filename = os.path.basename(path)
        with open(path, "rb") as fh:
            status, message = import_one(repo, File(fh, name=filename), filename, identity, request)
        _record(job, status, rel, message)
        if status in ("ok", "skip") and after in ("move", "delete"):
            try:
                _after_import(path, root, after, stamp)
            except OSError as exc:
                job.write(f"        could not {after} {rel}: {exc}")
        if n % 50 == 0:
            job.save(update_fields=["log", "imported", "skipped", "failed"])
    return _finish(job)


def import_folder(relpaths, python_repo, node_repo, user, after="keep", root=None, request=None,
                  source=ImportJob.SOURCE_FOLDER):
    """Route files by detected type (Python -> python_repo, npm -> node_repo); one ImportJob per repository.

    Returns (jobs, unrouted) where unrouted are files whose repository was not given (or that are not
    package files / not in the folder).
    """
    base = os.path.realpath(root or import_root())
    groups = {PYTHON: [], NODE: []}
    unrouted = []
    for rel in relpaths:
        path = resolve_inside(base, rel)
        detected = detect_path(path) if path and os.path.isfile(path) else None
        eco = detected.ecosystem if detected else None
        target = python_repo if eco == PYTHON else node_repo if eco == NODE else None
        (groups[eco] if target is not None else unrouted).append(rel)
    jobs = []
    for eco, repo in ((PYTHON, python_repo), (NODE, node_repo)):
        if repo is None or not groups[eco]:
            continue
        job = ImportJob.objects.create(source=source, repository=repo, created_by=user,
                                       query="\n".join(groups[eco][:500]))
        job.write(f"Import folder: {root or import_root()} (after import: {after})")
        jobs.append(run_local_import(job, groups[eco], user, after=after, root=root, request=request))
    return jobs, unrouted
