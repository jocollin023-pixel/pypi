"""Extract metadata from Python distributions and npm tarballs."""
import io
import json
import re
import tarfile
import zipfile
from email.parser import HeaderParser

from packaging.requirements import InvalidRequirement, Requirement

from django.utils.translation import gettext as _

from . import filetypes as ft

WHEEL_RE = re.compile(
    r"^(?P<name>[^-]+)-(?P<version>[^-]+)(-(?P<build>\d[^-]*))?-(?P<py>[^-]+)-(?P<abi>[^-]+)-(?P<plat>[^-]+)\.whl$"
)


class MetadataError(ValueError):
    pass


def python_file_kind(filename):
    """'bdist_wheel', 'sdist' or None, by extension (see registry.filetypes for the accepted formats)."""
    ext = ft.extension(filename)
    if ext == ".whl":
        return ft.WHEEL
    if ext in ft.PYTHON_SDIST_EXT:
        return ft.SDIST
    return None


def parse_python_filename(filename):
    """Return (name, version, python_tag) guessed from the file name."""
    ext = ft.extension(filename)
    if ext == ".whl":
        m = WHEEL_RE.match(filename)
        if not m:
            raise MetadataError(_("Invalid wheel filename: %(file)s") % {"file": filename})
        return m.group("name"), m.group("version"), m.group("py")
    if ext in ft.PYTHON_SDIST_EXT:
        stem = filename[: -len(ext)]
        if "-" not in stem:
            raise MetadataError(_("Invalid sdist filename: %(file)s") % {"file": filename})
        name, version = stem.rsplit("-", 1)
        return name, version, "source"
    raise MetadataError(_("Python packages must be %(ext)s files.") % {"ext": ft.PYTHON_EXT_TEXT})


def _parse_core_metadata(text):
    msg = HeaderParser().parsestr(text)
    body = msg.get_payload()
    data = {
        "name": msg.get("Name", ""),
        "version": msg.get("Version", ""),
        "summary": msg.get("Summary", "") or "",
        "home_page": msg.get("Home-page", "") or "",
        "author": msg.get("Author", "") or msg.get("Author-email", "") or "",
        "license": msg.get("License-Expression", "") or msg.get("License", "") or "",
        "keywords": msg.get("Keywords", "") or "",
        "requires_python": msg.get("Requires-Python", "") or "",
        "requires_dist": msg.get_all("Requires-Dist") or [],
        "project_urls": msg.get_all("Project-URL") or [],
        "description_content_type": msg.get("Description-Content-Type", "") or "",
        "description": (msg.get("Description") or body or "").strip(),
        "classifiers": msg.get_all("Classifier") or [],
    }
    if len(data["license"]) > 200:  # some projects paste the full licence text
        data["license"] = data["license"][:197] + "..."
    return data


def read_wheel_metadata(fileobj):
    try:
        with zipfile.ZipFile(fileobj) as zf:
            for name in zf.namelist():
                parts = name.split("/")
                if len(parts) == 2 and parts[0].endswith(".dist-info") and parts[1] == "METADATA":
                    return _parse_core_metadata(zf.read(name).decode("utf-8", "replace"))
    except zipfile.BadZipFile as exc:
        raise MetadataError(_("File is not a valid wheel (zip) archive.")) from exc
    raise MetadataError(_("Wheel does not contain a .dist-info/METADATA file."))


def read_wheel_tags(fileobj):
    """(compressed tag 'py3-none-any', build tag or '') from a wheel's .dist-info/WHEEL file."""
    fileobj.seek(0)
    try:
        with zipfile.ZipFile(fileobj) as zf:
            for name in zf.namelist():
                parts = name.split("/")
                if len(parts) == 2 and parts[0].endswith(".dist-info") and parts[1] == "WHEEL":
                    msg = HeaderParser().parsestr(zf.read(name).decode("utf-8", "replace"))
                    tags = [t.strip() for t in msg.get_all("Tag") or [] if t.count("-") == 2]
                    return compress_tags(tags), (msg.get("Build") or "").strip()
    except zipfile.BadZipFile as exc:
        raise MetadataError(_("File is not a valid wheel (zip) archive.")) from exc
    finally:
        fileobj.seek(0)
    return "", ""


def compress_tags(tags):
    """['py2-none-any', 'py3-none-any'] -> 'py2.py3-none-any' (the form used in wheel file names)."""
    if not tags:
        return ""
    py, abi, plat = ([], [], [])
    for tag in tags:
        for bucket, part in zip((py, abi, plat), tag.split("-")):
            for p in part.split("."):
                if p not in bucket:
                    bucket.append(p)
    return "-".join(".".join(b) for b in (py, abi, plat))


def escape_dist_name(name):
    """Project name as used in file names: runs of - _ . become '_', lower case ('Annotated-Doc' ->
    'annotated_doc')."""
    return re.sub(r"[-_.]+", "_", name).lower()


def python_filename(kind_ext, name, version, tags="", build=""):
    """The correct wheel / sdist file name for a project, e.g. ('.whl', 'annotated-doc', '0.0.4',
    'py3-none-any') -> 'annotated_doc-0.0.4-py3-none-any.whl'."""
    if kind_ext == ".whl":
        if not tags:
            raise MetadataError(_("Cannot work out the wheel's tags (no .dist-info/WHEEL file)."))
        parts = [escape_dist_name(name), version.replace("-", "_")]
        if build:
            parts.append(build)
        return "-".join(parts + [tags]) + ".whl"
    return f"{escape_dist_name(name)}-{version}{kind_ext}"


def read_sdist_metadata(fileobj, filename=""):
    """Core metadata from an sdist's top-level PKG-INFO (.tar.gz/.tgz/.tar.bz2/.tar.xz or .zip)."""
    if ft.extension(filename) == ".zip":
        try:
            data = ft.read_zip_member(fileobj, "PKG-INFO")
        except zipfile.BadZipFile as exc:
            raise MetadataError(_("File is not a valid .zip archive.")) from exc
        return _parse_core_metadata(data.decode("utf-8", "replace")) if data else None
    try:
        with tarfile.open(fileobj=fileobj, mode="r:*") as tf:
            candidates = [m for m in tf.getmembers() if m.isfile() and m.name.endswith("PKG-INFO")]
            candidates.sort(key=lambda m: m.name.count("/"))
            for member in candidates:
                if member.name.count("/") <= 1:
                    data = tf.extractfile(member).read().decode("utf-8", "replace")
                    return _parse_core_metadata(data)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise MetadataError(_("File is not a valid %(ext)s archive.") % {"ext": ft.extension(filename) or "tar"}) from exc
    return None  # sdists without PKG-INFO are tolerated; filename is used instead


def read_python_metadata(fileobj, filename):
    fileobj.seek(0)
    try:
        if ft.extension(filename) == ".whl":
            return read_wheel_metadata(fileobj)
        return read_sdist_metadata(fileobj, filename)
    finally:
        fileobj.seek(0)


def parse_requires_dist(requirements):
    """['requests (>=2.0); extra == "socks"'] -> [dict(name, specifier, marker, kind)]"""
    deps = []
    for raw in requirements:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = Requirement(raw)
        except InvalidRequirement:
            name = re.split(r"[\s;(<>=!~\[]", raw, maxsplit=1)[0]
            deps.append({"name": name, "specifier": "", "marker": "", "kind": "runtime"})
            continue
        marker = str(req.marker) if req.marker else ""
        kind = "optional" if "extra" in marker else "runtime"
        spec = str(req.specifier)
        if req.extras:
            spec = f"[{','.join(sorted(req.extras))}] {spec}".strip()
        deps.append({"name": req.name, "specifier": spec, "marker": marker, "kind": kind})
    return deps


def read_npm_tarball(fileobj):
    """Return package.json from an npm .tgz (it lives under 'package/')."""
    fileobj.seek(0)
    try:
        with tarfile.open(fileobj=fileobj, mode="r:gz") as tf:
            members = [m for m in tf.getmembers() if m.isfile() and m.name.endswith("package.json")]
            members.sort(key=lambda m: m.name.count("/"))
            for m in members:
                if m.name.count("/") == 1:
                    manifest = json.loads(tf.extractfile(m).read().decode("utf-8"))
                    readme = ""
                    prefix = m.name.split("/")[0] + "/"
                    for r in tf.getmembers():
                        if r.isfile() and r.name.lower() in (prefix + "readme.md", prefix + "readme"):
                            readme = tf.extractfile(r).read().decode("utf-8", "replace")
                            break
                    if readme and not manifest.get("readme"):
                        manifest["readme"] = readme
                    return manifest
    except (tarfile.TarError, OSError, EOFError, json.JSONDecodeError) as exc:
        raise MetadataError(_("File is not a valid npm tarball.")) from exc
    finally:
        fileobj.seek(0)
    raise MetadataError(_("npm tarball does not contain package/package.json."))


def npm_dependencies(manifest):
    deps = []
    for field, kind in (("dependencies", "runtime"), ("devDependencies", "dev"),
                        ("peerDependencies", "peer"), ("optionalDependencies", "optional")):
        value = manifest.get(field) or {}
        if isinstance(value, dict):
            for name, spec in value.items():
                deps.append({"name": name, "specifier": str(spec)[:255], "marker": "", "kind": kind})
    return deps


NPM_NAME_RE = re.compile(r"^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
PY_NAME_RE = re.compile(r"^([A-Z0-9]|[A-Z0-9][A-Z0-9._-]*[A-Z0-9])$", re.IGNORECASE)


_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def _SEMVER_OK(version):
    return bool(_SEMVER_RE.match(version)) and len(version) <= 128


def valid_npm_name(name):
    return bool(name) and len(name) <= 214 and bool(NPM_NAME_RE.match(name))


def valid_python_name(name):
    return bool(name) and len(name) <= 214 and bool(PY_NAME_RE.match(name))


def fix_npm_name(name):
    """A valid npm name made from an invalid one ('JSONStream' -> 'jsonstream', 'My Pkg!' -> 'my-pkg'),
    or '' if nothing usable is left."""
    name = (name or "").strip().lower()
    scope, _sep, base = name.rpartition("/") if name.startswith("@") else ("", "", name)

    def clean(part):
        part = re.sub(r"[^a-z0-9._~-]+", "-", part)
        part = re.sub(r"-{2,}", "-", part)
        return part.lstrip("._~-").rstrip("-")

    base = clean(base)
    scope = clean(scope.lstrip("@"))
    fixed = f"@{scope}/{base}" if scope and base else base
    fixed = fixed[:214].rstrip("-")
    return fixed if valid_npm_name(fixed) else ""


def fix_python_name(name):
    """A valid PEP 508 project name made from an invalid one ('my pkg!' -> 'my-pkg'), or ''."""
    fixed = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip())
    fixed = re.sub(r"-{2,}", "-", fixed)
    fixed = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", fixed)[:214]
    return fixed if valid_python_name(fixed) else ""


def python_filename_for(filename, old_name, new_name):
    """Rename the project part of a wheel/sdist filename ('my pkg-1.0.tar.gz' -> 'my-pkg-1.0.tar.gz')."""
    if not filename.startswith(old_name):
        old_name = parse_python_filename(filename)[0]
    prefix = re.sub(r"[-.]+", "_", new_name) if ft.extension(filename) == ".whl" else new_name
    return prefix + filename[len(old_name):]


def npm_tarball_filename(name, version):
    base = name.split("/")[-1]
    return f"{base}-{version}.tgz"


def as_bytes_io(data):
    return io.BytesIO(data)
