"""Import package files into a repository.

The hub is offline-only: it never contacts pypi.org or npmjs.com. Packages are brought in as files
(admin upload, `manage.py import_packages --dir`, or the standalone tools/hub-import tool, which does
the downloading on a separate machine).
"""
from django.utils import timezone

from tokens.auth import Identity

from .models import ImportJob
from .services import PublishError, import_npm_tarball, publish_python_file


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
