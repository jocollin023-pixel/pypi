"""Import package files from local storage, straight from disk (no upload).

  python manage.py import_packages                       # everything in HUB_IMPORT_DIR
  python manage.py import_packages --dir D:\\bundle --after move
  python manage.py import_packages --dir /srv/bundle --pypi-repo internal-py --npm-repo internal-npm
  python manage.py import_packages --dir /srv/bundle/python --repo pypi   # one repository only
  python manage.py import_packages --list                # show what would be imported

Python files (.whl, .tar.gz, .zip, .tar.bz2, .tar.xz) go to the Python repository, npm tarballs (.tgz,
.tar.gz) to the npm repository; .tar.gz/.tgz archives are opened to tell them apart. The hub never downloads
from the internet: build the folder with tools/hub-import (fetch) on a connected machine.
"""
import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.template.defaultfilters import filesizeformat

from registry import importers
from registry.models import NODE, PYTHON, ImportJob, Repository


class Command(BaseCommand):
    help = "Import Python (.whl/.tar.gz/.zip/.tar.bz2/.tar.xz) and npm (.tgz/.tar.gz) files from a local folder."

    def add_arguments(self, parser):
        parser.add_argument("--dir", help="Folder with package files (default: HUB_IMPORT_DIR)")
        parser.add_argument("--repo", help="Import only into this repository (only files of its type)")
        parser.add_argument("--pypi-repo", default="pypi", help="Repository for Python files (default: pypi)")
        parser.add_argument("--npm-repo", default="npm", help="Repository for npm files (default: npm)")
        parser.add_argument("--after", choices=["keep", "move", "delete"], default="keep",
                            help="What to do with imported/already-present files: keep (default), move to "
                                 "<dir>/_imported/<date-time>/, or delete. Failed files always stay.")
        parser.add_argument("--user", help="Username recorded as uploader/owner (default: first superuser)")
        parser.add_argument("--list", action="store_true", help="Only list the files, do not import")

    def _repo(self, slug, ecosystem):
        try:
            repo = Repository.objects.get(slug=slug)
        except Repository.DoesNotExist:
            raise CommandError(f"Repository {slug!r} does not exist")
        if ecosystem and repo.ecosystem != ecosystem:
            raise CommandError(f"Repository {slug!r} is a {repo.get_ecosystem_display()} repository")
        return repo

    def handle(self, *args, **opts):
        root = os.path.realpath(opts["dir"] or importers.import_root())
        if not os.path.isdir(root):
            raise CommandError(f"Not a directory: {root}")

        if opts["repo"]:
            repo = self._repo(opts["repo"], None)
            py_repo, npm_repo = (repo, None) if repo.ecosystem == PYTHON else (None, repo)
        else:
            py_repo = self._repo(opts["pypi_repo"], PYTHON)
            npm_repo = self._repo(opts["npm_repo"], NODE)

        files, _ = importers.scan_import_dir(root, py_repo, npm_repo, limit=10 ** 9)
        files = [f for f in files if (py_repo if f.ecosystem == PYTHON else npm_repo) is not None]
        if not files:
            raise CommandError(f"No package files found in {root}")

        if opts["list"]:
            for f in files:
                state = "present" if f.present else "new"
                kind = {"bdist_wheel": "wheel", "sdist": "sdist"}.get(f.kind, "npm")
                self.stdout.write(f"{state:8} {f.ecosystem:7} {kind:6} {filesizeformat(f.size):>10}  {f.relpath}")
            new = sum(1 for f in files if not f.present)
            self.stdout.write(f"{len(files)} files, {new} new")
            return

        User = get_user_model()
        user = (User.objects.filter(username=opts["user"]).first() if opts["user"]
                else User.objects.filter(is_superuser=True).order_by("pk").first())
        if user is None:
            raise CommandError("No user found; pass --user or create a superuser first")

        jobs, _ = importers.import_folder([f.relpath for f in files], py_repo, npm_repo, user,
                                          after=opts["after"], root=root, source=ImportJob.SOURCE_TOOL)
        for job in jobs:
            self.stdout.write(job.log)
            style = self.style.SUCCESS if not job.failed else self.style.WARNING
            self.stdout.write(style(f"Job #{job.pk} ({job.repository.slug}): {job.imported} imported, "
                                    f"{job.skipped} skipped, {job.failed} failed"))
