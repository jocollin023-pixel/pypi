"""Import package files from a directory (offline import).

  python manage.py import_packages --repo pypi --dir /srv/bundle/python
  python manage.py import_packages --repo npm  --dir /srv/bundle/npm --user alice

The hub never downloads from the internet. Use tools/hub-import (fetch) on a connected machine to
build the directory.
"""
import os

from django.contrib.auth import get_user_model
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from registry import importers
from registry.models import ImportJob, Repository


class Command(BaseCommand):
    help = "Import .whl/.tar.gz (Python) or .tgz (npm) files from a directory, recursively."

    def add_arguments(self, parser):
        parser.add_argument("--repo", required=True, help="Target repository slug")
        parser.add_argument("--dir", required=True, help="Directory containing package files")
        parser.add_argument("--user", help="Username recorded as uploader/owner (default: first superuser)")

    def handle(self, *args, **opts):
        try:
            repo = Repository.objects.get(slug=opts["repo"])
        except Repository.DoesNotExist:
            raise CommandError(f"Repository {opts['repo']!r} does not exist")
        if not os.path.isdir(opts["dir"]):
            raise CommandError(f"Not a directory: {opts['dir']}")
        User = get_user_model()
        user = (User.objects.filter(username=opts["user"]).first() if opts["user"]
                else User.objects.filter(is_superuser=True).order_by("pk").first())
        if user is None:
            raise CommandError("No user found; pass --user or create a superuser first")

        wanted = (".whl", ".tar.gz") if repo.is_python else (".tgz",)
        paths = sorted(os.path.join(root, n) for root, _, names in os.walk(opts["dir"])
                       for n in names if n.endswith(wanted))
        if not paths:
            raise CommandError(f"No {'/'.join(wanted)} files found in {opts['dir']}")

        job = ImportJob.objects.create(source=ImportJob.SOURCE_TOOL, repository=repo, created_by=user,
                                       query=f"dir: {opts['dir']}")
        handles = [open(p, "rb") for p in paths]
        try:
            files = [File(h, name=os.path.basename(p)) for h, p in zip(handles, paths)]
            importers.run_upload_import(job, files, user)
        finally:
            for h in handles:
                h.close()
        self.stdout.write(job.log)
        self.stdout.write(self.style.SUCCESS(
            f"Job #{job.pk}: {job.imported} imported, {job.skipped} skipped, {job.failed} failed"))
