"""Installed (unpacked) npm packages: folders with a package.json, such as the ones inside node_modules.

npm installs a package by unpacking its tarball, so an installed folder holds exactly the files that were
published. The importer packs such a folder back into a tarball, the way `npm pack` does, and imports that:

* files go under `package/`, sorted, with fixed times and modes, so packing the same folder twice gives
  the same bytes;
* `node_modules` is left out: dependencies installed inside a package are separate packages, found and
  imported on their own;
* files that are symlinks pointing outside the package folder are left out, so a link can never put other
  server files into a package;
* the `_resolved`, `_integrity`, `_from`, ... fields that older npm versions write into an installed
  package.json are removed.
"""
import gzip
import json
import os
import tarfile
import tempfile

from .metadata import MetadataError

NODE_MODULES = "node_modules"
MANIFEST = "package.json"
TAR_MTIME = 499162500  # 1985-10-26 08:15:00 UTC, the time npm pack writes into every entry
SPOOL_BYTES = 32 * 1024 * 1024


def read_manifest(path):
    """package.json of folder `path` as a dict, or None if there is none or it can't be read."""
    try:
        with open(os.path.join(path, MANIFEST), "rb") as fh:
            data = json.loads(fh.read().decode("utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def importable(manifest):
    """True for a publishable package: it has a name and a version and is not marked private."""
    return (bool(manifest) and isinstance(manifest.get("name"), str) and bool(manifest.get("name"))
            and isinstance(manifest.get("version"), str) and bool(manifest.get("version"))
            and manifest.get("private") is not True)


def _inside(base, path):
    try:
        return os.path.commonpath([base, path]) == base
    except ValueError:  # another drive on Windows
        return False


def package_files(path):
    """(relative name with /, absolute path) of every file to pack, sorted."""
    base = os.path.realpath(path)
    out = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d != NODE_MODULES
                             and _inside(base, os.path.realpath(os.path.join(dirpath, d))))
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            real = os.path.realpath(full)
            if not _inside(base, real) or not os.path.isfile(real):
                continue
            out.append((os.path.relpath(full, base).replace("\\", "/"), real))
    return sorted(out)


def folder_size(path):
    total = 0
    for _, real in package_files(path):
        try:
            total += os.path.getsize(real)
        except OSError:
            pass
    return total


def _clean_manifest(raw):
    """package.json bytes without npm's install-time "_..." fields (unchanged if there are none)."""
    data = json.loads(raw.decode("utf-8-sig"))
    cleaned = {k: v for k, v in data.items() if not k.startswith("_")}
    if len(cleaned) == len(data):
        return raw
    return (json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def pack(path):
    """Pack installed package folder `path` into an npm tarball. Returns (file object at 0, manifest)."""
    manifest = read_manifest(path)
    if manifest is None:
        raise MetadataError("The folder has no readable package.json.")
    if not importable(manifest):
        raise MetadataError("package.json has no name or version, or the package is private.")
    out = tempfile.SpooledTemporaryFile(max_size=SPOOL_BYTES)
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as gz, \
            tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for rel, real in package_files(path):
            with open(real, "rb") as fh:
                data = fh.read()
            if rel == MANIFEST:
                data = _clean_manifest(data)
            info = tarfile.TarInfo("package/" + rel)
            info.size, info.mtime, info.mode = len(data), TAR_MTIME, 0o644
            info.uname = info.gname = ""
            tf.addfile(info, _Bytes(data))
    out.seek(0)
    return out, manifest


class _Bytes:
    """Minimal file object over bytes for TarFile.addfile (avoids a second copy in io.BytesIO)."""

    def __init__(self, data):
        self.data, self.pos = data, 0

    def read(self, size=-1):
        end = len(self.data) if size is None or size < 0 else self.pos + size
        chunk = self.data[self.pos:end]
        self.pos += len(chunk)
        return chunk


def find_packages(root, skip=()):
    """Installed package folders under `root` (root itself excluded).

    A folder with a package.json is a package (or a project, when it is private or has no version); below it
    only its node_modules folder is searched, so test fixtures inside a package are never taken for packages.
    Folders reached twice (pnpm links, junctions) are listed once; top-level folders named in `skip` are not
    searched. Yields (absolute path, manifest).
    """
    root = os.path.realpath(root)
    seen = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        real = os.path.realpath(dirpath)
        if real in seen or not _inside(root, real):
            dirnames[:] = []
            continue
        seen.add(real)
        if real != root and MANIFEST in filenames:
            manifest = read_manifest(dirpath)
            if importable(manifest):
                yield dirpath, manifest
            dirnames[:] = [d for d in dirnames if d == NODE_MODULES]
            continue
        in_node_modules = os.path.basename(dirpath) == NODE_MODULES
        dirnames[:] = sorted(d for d in dirnames
                             if (not d.startswith(".") or (in_node_modules and d == ".pnpm"))
                             and not (real == root and d in skip))
