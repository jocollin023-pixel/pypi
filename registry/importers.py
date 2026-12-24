"""Import package files into a repository.

The hub is offline-only: it never contacts pypi.org or npmjs.com. Packages are brought in as files:

* admin browser upload (Admin -> Import packages -> Upload files)
* the server's import folder (HUB_IMPORT_DIR): files copied onto the server are imported straight from
  disk, without an HTTP upload (Admin -> Import packages -> Import folder, or `manage.py import_packages`)
* the standalone tools/hub-import tool, which downloads on a connected machine and pushes over HTTP

Besides package files, the import folder may hold installed npm packages: a node_modules tree or unpacked
package folders. Each folder with a package.json is packed into a tarball and imported (see registry.npmdir).
"""
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass

from django import db
from django.conf import settings
from django.core.files import File
from django.utils import timezone

from tokens.auth import Identity

from . import filetypes as ft
from . import npmdir
from .metadata import (MetadataError, fix_python_name, parse_python_filename, python_filename, read_npm_tarball,
                       read_python_metadata, read_wheel_tags, valid_python_name)
from .models import NODE, PYTHON, ImportJob, Package, PackageFile, normalize_name
from .services import PublishError, import_npm_tarball, publish_python_file, rename_note

logger = logging.getLogger(__name__)

DONE_FOLDER = "_imported"
MAX_SCAN = 5000
NPM_DIR = "npm_dir"  # LocalFile.kind of an installed npm package folder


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
            pf = publish_python_file(repo, fileobj, name, identity, request=request, source="import")
        else:
            pf = import_npm_tarball(repo, fileobj, identity, request=request, filename=name)
        return "ok", rename_note(pf)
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
        job.write(f"OK      {name}" + (f": {message}" if message else ""))
    elif status == "skip":
        job.skipped += 1
        job.write(f"SKIP    {name}: {message}")
    else:
        job.failed += 1
        job.write(f"FAIL    {name}: {message}")


def import_npm_folder(repo, path, identity, request=None):
    """Pack an installed npm package folder and import it. Returns ("ok" | "skip" | "fail", message)."""
    try:
        fileobj, manifest = npmdir.pack(path)
    except (MetadataError, OSError, ValueError) as exc:
        return "fail", str(exc)
    with fileobj:
        name = f"{manifest['name'].replace('/', '-').lstrip('@')}-{manifest['version']}.tgz"
        return import_one(repo, File(fileobj, name=name), name, identity, request)


def run_upload_import(job, files, user, request=None, final=True):
    """Import uploaded files into job.repository.

    The console sends a large upload in several requests (batches) that all add to one job: only the last
    one passes final=True, which marks the job finished; until then it stays "running"."""
    identity = Identity(user=user)
    for f in files:
        job.current = f.name[:255]
        status, message = import_one(job.repository, f, f.name, identity, request)
        _record(job, status, f.name, message)
    job.current = ""
    if final:
        return _finish(job)
    job.save()
    return job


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
    stored_filename: str = ""  # set when the file name is wrong and will be corrected on import


def scan_import_dir(root=None, python_repo=None, node_repo=None, limit=MAX_SCAN):
    """Package files and installed npm package folders waiting in the import folder (the _imported archive
    is skipped). Files inside package folders and node_modules (test fixtures and the like) are not listed."""
    root = os.path.realpath(root or import_root())
    found = []
    if not os.path.isdir(root):
        return found, False
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root):
        if os.path.realpath(dirpath) != root and npmdir.MANIFEST in filenames:
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if d not in (DONE_FOLDER, npmdir.NODE_MODULES)
                             and not d.startswith("."))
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
    for path, manifest in npmdir.find_packages(root, skip=(DONE_FOLDER,)):
        if len(found) >= limit:
            truncated = True
            break
        found.append(LocalFile(relpath=os.path.relpath(path, root).replace("\\", "/"), path=path, ecosystem=NODE,
                               kind=NPM_DIR, size=npmdir.folder_size(path), name=manifest["name"],
                               version=manifest["version"]))
    _mark_present(found, python_repo, node_repo)
    return found, truncated


def _python_file_name(path, fn):
    """(name, version, filename the hub will store). A file name that is not a valid wheel/sdist name
    ('annotated_doc.whl') is rebuilt from the metadata inside the file, as the import does."""
    try:
        name, version, _ = parse_python_filename(fn)
        return name, version, fn
    except MetadataError:
        detected = ft.detect(fn, path=path)
        with open(path, "rb") as fh:
            meta = read_python_metadata(fh, fn) or {}
            tags, build = read_wheel_tags(fh) if detected.kind == ft.WHEEL else ("", "")
        name, version = meta.get("name", ""), meta.get("version", "")
        if not name or not version:
            raise
        fixed = fix_python_name(name) if not valid_python_name(name) else name
        return name, version, python_filename(detected.ext, fixed or name, version, tags, build)


def _mark_present(files, python_repo, node_repo):
    stored_as = {}
    for f in files:
        if f.ecosystem != PYTHON:
            continue
        fn = os.path.basename(f.path)
        try:
            f.name, f.version, stored_as[f.path] = _python_file_name(f.path, fn)
            if stored_as[f.path] != fn:
                f.stored_filename = stored_as[f.path]
        except (MetadataError, OSError, ValueError):
            pass  # shown without name/version; the import itself reports the problem
    if python_repo is not None and stored_as:
        existing = set(PackageFile.objects.filter(repository=python_repo, filename__in=stored_as.values())
                       .values_list("filename", flat=True))
    else:
        existing = set()
    for f in files:
        if f.ecosystem == PYTHON:
            f.present = stored_as.get(f.path) in existing
            continue
        if f.kind == NPM_DIR:
            if node_repo is not None:
                pkg = Package.lookup(node_repo, f.name)
                f.present = bool(pkg and pkg.versions.filter(version=f.version).exists())
            continue
        try:
            with open(f.path, "rb") as fh:
                manifest = read_npm_tarball(fh)
            f.name, f.version = manifest.get("name", ""), str(manifest.get("version", ""))
            if node_repo is not None and f.name:
                pkg = Package.lookup(node_repo, f.name)
                f.present = bool(pkg and pkg.versions.filter(version=f.version).exists())
        except (MetadataError, OSError, ValueError):
            pass


def _after_import(path, root, after, stamp):
    """Move a processed file into _imported/<stamp>/ (keeping sub-folders) or delete it."""
    if after == "delete":
        os.remove(path)
    elif after == "move":
        dest = os.path.join(root, DONE_FOLDER, stamp, os.path.relpath(path, root))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(path, dest)


PROGRESS_FIELDS = ["log", "imported", "skipped", "failed", "total", "current", "updated_at"]
PROGRESS_SAVE_SECONDS = 0.5


def run_local_import(job, relpaths, user, after="keep", root=None, request=None, progress=None):
    """Import files from the import folder into job.repository, directly from disk (no HTTP upload).

    `after` decides what happens to a file that was imported or was already present: "keep", "move"
    (to _imported/<date-time>/, keeping sub-folders) or "delete". Failed files are always left in place
    so they can be fixed and retried.

    Progress (job.total, the counters, job.current and the log) is saved while the import runs, at most
    every PROGRESS_SAVE_SECONDS, so the console can show it. `progress(job, n, status, rel, message)` is
    called after every item (the command line prints it).
    """
    root = os.path.realpath(root or import_root())
    repo = job.repository
    identity = Identity(user=user)
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    folder_note = False
    job.total = len(relpaths)
    job.save(update_fields=PROGRESS_FIELDS)
    last_save = time.monotonic()
    for n, rel in enumerate(relpaths, 1):
        path = resolve_inside(root, rel)
        is_folder = path is not None and os.path.isdir(path)
        label = rel + "/" if is_folder else rel
        job.current = label[:255]
        if time.monotonic() - last_save >= PROGRESS_SAVE_SECONDS:
            job.save(update_fields=PROGRESS_FIELDS)   # show which (possibly large) item is being worked on
            last_save = time.monotonic()
        if is_folder:
            # installed package folder: packed and imported; never moved or deleted, because other packages
            # (its node_modules) live inside it
            status, message = import_npm_folder(repo, path, identity, request)
            _record(job, status, label, message)
            if after in ("move", "delete") and not folder_note:
                job.write(f"        installed package folders are left in place (after import: {after} "
                          f"applies to package files only)")
                folder_note = True
        elif path is None or not os.path.isfile(path):
            status, message = "fail", "not found in the import folder"
            _record(job, status, rel, message)
        else:
            filename = os.path.basename(path)
            with open(path, "rb") as fh:
                status, message = import_one(repo, File(fh, name=filename), filename, identity, request)
            _record(job, status, rel, message)
            if status in ("ok", "skip") and after in ("move", "delete"):
                try:
                    _after_import(path, root, after, stamp)
                except OSError as exc:
                    job.write(f"        could not {after} {rel}: {exc}")
        if progress is not None:
            progress(job, n, status, label, message)
        if time.monotonic() - last_save >= PROGRESS_SAVE_SECONDS:
            job.save(update_fields=PROGRESS_FIELDS)
            last_save = time.monotonic()
    job.current = ""
    return _finish(job)


def plan_folder_import(relpaths, python_repo, node_repo, user, after="keep", root=None,
                       source=ImportJob.SOURCE_FOLDER):
    """Route files by detected type (Python -> python_repo, npm -> node_repo) and create one ImportJob per
    repository, not yet run. Returns ([(job, relpaths), ...], unrouted) where unrouted are files whose
    repository was not given (or that are not package files / not in the folder)."""
    base = os.path.realpath(root or import_root())
    groups = {PYTHON: [], NODE: []}
    unrouted = []
    for rel in relpaths:
        path = resolve_inside(base, rel)
        if path and os.path.isdir(path):
            eco = NODE if npmdir.importable(npmdir.read_manifest(path)) else None
        else:
            detected = detect_path(path) if path and os.path.isfile(path) else None
            eco = detected.ecosystem if detected else None
        target = python_repo if eco == PYTHON else node_repo if eco == NODE else None
        (groups[eco] if target is not None else unrouted).append(rel)
    plan = []
    for eco, repo in ((PYTHON, python_repo), (NODE, node_repo)):
        if repo is None or not groups[eco]:
            continue
        job = ImportJob.objects.create(source=source, repository=repo, created_by=user, total=len(groups[eco]),
                                       query="\n".join(groups[eco][:500]))
        job.write(f"Import folder: {root or import_root()} (after import: {after})")
        job.save(update_fields=["log"])
        plan.append((job, groups[eco]))
    return plan, unrouted


def run_plan(plan, user, after="keep", root=None, request=None, progress=None):
    """Run planned jobs one after the other. A crash marks the job failed instead of leaving it "running"."""
    for job, rels in plan:
        try:
            run_local_import(job, rels, user, after=after, root=root, request=request, progress=progress)
        except Exception as exc:  # noqa: BLE001 - recorded on the job; the next job still runs
            logger.exception("Import job %s crashed", job.pk)
            job.write(f"ERROR   the import stopped: {type(exc).__name__}: {exc}")
            job.failed += max(0, len(rels) - job.done)
            job.current = ""
            _finish(job)
    return [job for job, _ in plan]


def import_folder(relpaths, python_repo, node_repo, user, after="keep", root=None, request=None,
                  source=ImportJob.SOURCE_FOLDER, progress=None):
    """Plan and run a folder import in this thread. Returns (jobs, unrouted)."""
    plan, unrouted = plan_folder_import(relpaths, python_repo, node_repo, user, after=after, root=root,
                                        source=source)
    return run_plan(plan, user, after=after, root=root, request=request, progress=progress), unrouted


def start_folder_import(relpaths, python_repo, node_repo, user, after="keep", root=None, request=None):
    """Plan a folder import and run it in a background thread, so the page can show progress while it runs.
    Returns (jobs, unrouted) right away; the jobs are "running" until the thread finishes them.

    With settings.IMPORT_BACKGROUND off (the tests), the import runs before this returns."""
    plan, unrouted = plan_folder_import(relpaths, python_repo, node_repo, user, after=after, root=root)
    if not plan:
        return [], unrouted
    if not getattr(settings, "IMPORT_BACKGROUND", True):
        return run_plan(plan, user, after=after, root=root, request=request), unrouted

    def work():
        try:
            run_plan(plan, user, after=after, root=root, request=request)
        finally:
            db.connections.close_all()   # this thread's own database connection

    threading.Thread(target=work, name=f"import-job-{plan[0][0].pk}", daemon=True).start()
    return [job for job, _ in plan], unrouted
