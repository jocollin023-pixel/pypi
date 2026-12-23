"""Import packages on the server itself.

  python manage.py import_packages --repo pypi --dir /srv/wheels
  python manage.py import_packages --repo pypi --pypi requests flask==3.0.0 [--all-versions]
  python manage.py import_packages --repo npm --npm lodash @types/node@20.11.0
"""
import os

from django.contrib.auth import get_user_model
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from registry import importers
from registry.models import ImportJob, Repository


class Command(BaseCommand):
    help = "Import packages from a directory or from upstream registries."

    def add_arguments(self, parser):
        parser.add_argument("--repo", required=True, help="Target repository slug")
        parser.add_argument("--user", help="Username recorded as uploader/owner (default: first superuser)")
        parser.add_argument("--dir", help="Directory containing .whl/.tar.gz/.tgz files (recursive)")
        parser.add_argument("--pypi", nargs="*", help="Package specs to fetch from PyPI")
        parser.add_argument("--npm", nargs="*", help="Package specs to fetch from npmjs")
        parser.add_argument("--all-versions", action="store_true", help="Import the newest 20 versions")

    def handle(self, *args, **opts):
        try:
            repo = Repository.objects.get(slug=opts["repo"])
        except Repository.DoesNotExist:
            raise CommandError(f"Repository {opts['repo']!r} does not exist")
        User = get_user_model()
        user = (User.objects.filter(username=opts["user"]).first() if opts["user"]
                else User.objects.filter(is_superuser=True).order_by("pk").first())
        if user is None:
            raise CommandError("No user found; pass --user or create a superuser first")
        mode = "all" if opts["all_versions"] else "latest"

        if opts["dir"]:
            paths = []
            for root, _, names in os.walk(opts["dir"]):
                for n in sorted(names):
                    if n.endswith((".whl", ".tar.gz")) and repo.is_python or n.endswith(".tgz") and repo.is_node:
                        paths.append(os.path.join(root, n))
            job = ImportJob.objects.create(source=ImportJob.SOURCE_TOOL, repository=repo, created_by=user,
                                           query=f"dir: {opts['dir']}")
            handles = [open(p, "rb") for p in paths]
            try:
                files = [File(h, name=os.path.basename(p)) for h, p in zip(handles, paths)]
                importers.run_upload_import(job, files, user)
            finally:
                for h in handles:
                    h.close()
            self._report(job)
        if opts["pypi"]:
            if not repo.is_python:
                raise CommandError("--pypi requires a Python repository")
            job = ImportJob.objects.create(source=ImportJob.SOURCE_PYPI, repository=repo, created_by=user,
                                           query="\n".join(opts["pypi"]))
            importers.run_pypi_import(job, opts["pypi"], mode, user)
            self._report(job)
        if opts["npm"]:
            if not repo.is_node:
                raise CommandError("--npm requires a Node repository")
            job = ImportJob.objects.create(source=ImportJob.SOURCE_NPM, repository=repo, created_by=user,
                                           query="\n".join(opts["npm"]))
            importers.run_npm_import(job, opts["npm"], mode, user)
            self._report(job)

    def _report(self, job):
        self.stdout.write(job.log)
        self.stdout.write(self.style.SUCCESS(
            f"Job #{job.pk}: {job.imported} imported, {job.skipped} skipped, {job.failed} failed"))
