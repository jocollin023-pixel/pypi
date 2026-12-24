"""Which package files the hub accepts, and whether a file is a Python or a Node package.

    Python  .whl                                   wheel (built distribution)
            .tar.gz  .zip  .tar.bz2  .tar.xz  .tgz source distribution (sdist)
    Node    .tgz  .tar.gz                          npm tarball (npm pack / registry download)

The extension alone is ambiguous for .tar.gz and .tgz (both ecosystems use them), so for those the archive
is opened: a top-level PKG-INFO, setup.py, setup.cfg or pyproject.toml means a Python sdist, a top-level
package.json means an npm tarball. Python markers win, because many Python projects also ship a
package.json for their front-end code. If the archive cannot be read, the extension decides (.tgz -> npm,
.tar.gz -> Python), and the importer then reports what is wrong with the file.
"""
import os
import tarfile
import zipfile
from dataclasses import dataclass

PYTHON = "python"
NODE = "node"

WHEEL = "bdist_wheel"
SDIST = "sdist"
NPM = "npm"

KIND_LABELS = {WHEEL: "wheel", SDIST: "source (sdist)", NPM: "npm tarball"}

PYTHON_SDIST_EXT = (".tar.gz", ".zip", ".tar.bz2", ".tar.xz", ".tgz")
PYTHON_EXT = (".whl",) + PYTHON_SDIST_EXT
NODE_EXT = (".tgz", ".tar.gz")
AMBIGUOUS_EXT = (".tar.gz", ".tgz")
ALL_EXT = tuple(dict.fromkeys(PYTHON_EXT + NODE_EXT))

# for <input type="file" accept=...> and messages
ACCEPT_ATTR = ",".join(ALL_EXT + (".gz", ".bz2", ".xz"))
PYTHON_EXT_TEXT = ".whl, .tar.gz, .zip, .tar.bz2, .tar.xz"
NODE_EXT_TEXT = ".tgz, .tar.gz"

PYTHON_MARKERS = {"PKG-INFO", "setup.py", "setup.cfg", "pyproject.toml"}
NODE_MARKERS = {"package.json"}

CONTENT_TYPES = {".whl": "application/zip", ".zip": "application/zip", ".tar.gz": "application/gzip",
                 ".tgz": "application/gzip", ".tar.bz2": "application/x-bzip2", ".tar.xz": "application/x-xz"}


@dataclass(frozen=True)
class FileType:
    ecosystem: str  # PYTHON or NODE
    kind: str       # WHEEL, SDIST or NPM
    ext: str

    @property
    def label(self):
        return KIND_LABELS[self.kind]


def extension(filename):
    """The package extension of `filename` ('.tar.gz', '.whl', ...) or '' if it is not a package file."""
    low = filename.lower()
    for ext in sorted(ALL_EXT, key=len, reverse=True):
        if low.endswith(ext):
            return ext
    return ""


def content_type(filename):
    return CONTENT_TYPES.get(extension(filename), "application/octet-stream")


def _top_level_names(fileobj):
    """File names directly inside the archive's single top folder ('pkg-1.0/PKG-INFO' -> 'PKG-INFO')."""
    fileobj.seek(0)
    names = set()
    try:
        with tarfile.open(fileobj=fileobj, mode="r:*") as tf:
            for m in tf:
                parts = m.name.lstrip("./").split("/")
                if m.isfile() and len(parts) == 2:
                    names.add(parts[1])
    finally:
        fileobj.seek(0)
    return names


def sniff_tarball(fileobj):
    """PYTHON, NODE or None for a .tar.gz / .tgz archive, by its top-level files."""
    try:
        names = _top_level_names(fileobj)
    except (tarfile.TarError, OSError, EOFError):
        return None
    if names & PYTHON_MARKERS:
        return PYTHON
    if names & NODE_MARKERS:
        return NODE
    return None


def detect(filename, fileobj=None, path=None):
    """FileType for a package file, or None if the extension is not a package format at all.

    Pass the open file (`fileobj`) or its `path` so ambiguous tarballs can be inspected; without either the
    extension decides.
    """
    ext = extension(os.path.basename(filename))
    if not ext:
        return None
    if ext == ".whl":
        return FileType(PYTHON, WHEEL, ext)
    if ext not in AMBIGUOUS_EXT:
        return FileType(PYTHON, SDIST, ext)
    eco = None
    if fileobj is not None:
        eco = sniff_tarball(fileobj)
    elif path is not None:
        try:
            with open(path, "rb") as fh:
                eco = sniff_tarball(fh)
        except OSError:
            eco = None
    if eco is None:
        eco = NODE if ext == ".tgz" else PYTHON
    return FileType(eco, SDIST if eco == PYTHON else NPM, ext)


def read_zip_member(fileobj, wanted):
    """Contents of `<top>/<wanted>` from a zip sdist, or None."""
    fileobj.seek(0)
    try:
        with zipfile.ZipFile(fileobj) as zf:
            for name in sorted(zf.namelist(), key=lambda n: n.count("/")):
                parts = name.split("/")
                if len(parts) == 2 and parts[1] == wanted:
                    return zf.read(name)
    finally:
        fileobj.seek(0)
    return None
