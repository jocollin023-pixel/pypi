"""Missing dependencies: what hosted packages need that the hub can't provide.

* `report()` checks the dependencies declared by hosted packages (their latest version, or every version)
  against what each repository hosts. A dependency is missing when no package of that name is hosted, or
  when one is but none of its versions fits the required range.
* `platform_builds()` lists, for npm packages that ship native builds as optional dependencies (esbuild,
  rollup, swc, ...), which operating system / processor builds are hosted.
* `record_request()` remembers packages that pip or npm asked for and that are not hosted.

Nothing here contacts the internet: the report says what to fetch with tools/hub-import.
"""
import re
from collections import defaultdict
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from . import semver
from .clients import identify
from .models import NODE, PYTHON, Dependency, MissingRequest, PackageVersion, normalize_name
from .versioning import latest

ABSENT = "absent"        # no package of that name is hosted
NO_MATCH = "no_match"    # hosted, but no version fits the range


_EXTRA_MARKER = re.compile(r"""\bextra\s*==\s*["'][^"']*["']""")
_EXTRAS_SPEC = re.compile(r"^\s*\[([^\]]*)\]\s*(.*)$")


def environment_marker(marker):
    """The part of a Python marker that depends on the environment (python_version, sys_platform, ...),
    without `extra == "..."`. "" when the dependency applies everywhere (within its extra)."""
    rest = _EXTRA_MARKER.sub("", marker or "")
    rest = re.sub(r"^\s*(and|or)\b|\b(and|or)\s*$", "", rest.strip()).strip()
    rest = re.sub(r"^\(\s*\)$", "", rest)
    return "" if re.fullmatch(r"[\s()]*((and|or)[\s()]*)*", rest) else rest


def split_extras(specifier):
    """("toml", ">=7.2") for "[toml] >=7.2"; ("", spec) without extras."""
    m = _EXTRAS_SPEC.match(specifier or "")
    return (m.group(1).strip(), m.group(2).strip()) if m else ("", (specifier or "").strip())


@dataclass
class Need:
    package: str
    version: str
    specifier: str
    kind: str
    marker: str

    @property
    def condition(self):
        """Environment condition (Python markers such as python_version < "3.11"), or ""."""
        return environment_marker(self.marker)


@dataclass
class MissingDependency:
    repository: object
    name: str
    normalized: str
    status: str
    hosted_versions: list
    needs: list = field(default_factory=list)
    kinds: set = field(default_factory=set)
    platform: str = ""

    @property
    def specifiers(self):
        return sorted({n.specifier for n in self.needs if n.specifier})

    @property
    def conditional(self):
        """True when every package needs it only under an environment condition (Python version, OS, ...)."""
        return bool(self.needs) and all(n.condition for n in self.needs)

    @property
    def conditions(self):
        return sorted({n.condition for n in self.needs if n.condition})

    @property
    def fetch_spec(self):
        """Argument for `hub_import.py fetch`: the range most packages ask for."""
        specs = [n.specifier for n in self.needs if n.specifier]
        spec = max(set(specs), key=specs.count) if specs else ""
        if self.repository.ecosystem == NODE:
            return f"{self.name}@{spec}" if spec else self.name
        extras, spec = split_extras(spec)
        return f"{self.name}{f'[{extras}]' if extras else ''}{spec}"


# ---------------------------------------------------------------- hosted versions


def _hosted(repository):
    """normalized name -> list of approved version strings (renamed packages are found by their old name too)."""
    eco = repository.ecosystem
    out = defaultdict(list)
    rows = PackageVersion.objects.filter(package__repository=repository, approved=True).values_list(
        "package__normalized_name", "package__original_name", "version")
    for normalized, original, version in rows:
        out[normalized].append(version)
        if original:
            out[normalize_name(eco, original)].append(version)
    return out


def _python_fits(versions, specifier):
    try:
        spec = SpecifierSet(specifier or "")
    except InvalidSpecifier:
        return True   # can't tell: don't report it
    parsed = []
    for v in versions:
        try:
            parsed.append(Version(v))
        except InvalidVersion:
            continue
    if not parsed:
        return not versions
    return bool(list(spec.filter(parsed))) or bool(list(spec.filter(parsed, prereleases=True)))


def _npm_fits(versions, specifier):
    results = [semver.satisfies(v, specifier) for v in versions]
    if any(r is True for r in results):
        return True
    return all(r is None for r in results)   # not a range (tag, git URL, ...): can't tell, so not reported


def fits(ecosystem, versions, specifier):
    return (_python_fits if ecosystem == PYTHON else _npm_fits)(versions, specifier)


# ---------------------------------------------------------------- platform builds

_OS = {"win32": "win32", "windows": "win32", "linux": "linux", "darwin": "darwin", "macos": "darwin",
       "freebsd": "freebsd", "openbsd": "openbsd", "netbsd": "netbsd", "sunos": "sunos", "aix": "aix",
       "android": "android", "openharmony": "openharmony"}
_CPU = {"x64": "x64", "x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64", "ia32": "ia32",
        "x86": "ia32", "arm": "arm", "armv7": "arm", "ppc64": "ppc64", "ppc64le": "ppc64", "s390x": "s390x",
        "riscv64": "riscv64", "loong64": "loong64", "mips64el": "mips64el", "universal": "universal"}
_ABI = {"gnu", "musl", "msvc", "gnueabihf", "musleabihf", "eabi", "eabihf"}
COMMON_PLATFORMS = ["win32-x64", "win32-arm64", "linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64"]


def platform_of(name):
    """("linux-x64", "gnu") for "@rollup/rollup-linux-x64-gnu", ("darwin-any", "") for fsevents, else None."""
    low = name.lower()
    if low == "fsevents":
        return "darwin-any", ""
    tokens = re.split(r"[-_/@.]+", low)
    os_ = next((_OS[t] for t in tokens if t in _OS), None)
    cpu = next((_CPU[t] for t in tokens if t in _CPU), None)
    if not os_ or not cpu:
        return None
    abi = next((t for t in tokens if t in _ABI), "")
    return f"{os_}-{cpu}", abi


def platform_label(name):
    p = platform_of(name)
    return "" if p is None else p[0] + (f" ({p[1]})" if p[1] else "")


# ---------------------------------------------------------------- report


def _checked_versions(repository, all_versions):
    versions = list(PackageVersion.objects.filter(package__repository=repository, approved=True)
                    .select_related("package"))
    if all_versions:
        return versions
    by_package = defaultdict(list)
    for v in versions:
        by_package[v.package_id].append(v)
    eco = repository.ecosystem
    out = []
    for items in by_package.values():
        best = latest([v.version for v in items], eco)
        out.append(next(v for v in items if v.version == best))
    return out


def report(repositories, kinds=(Dependency.KIND_RUNTIME,), all_versions=False):
    """Missing dependencies of the hosted packages in `repositories`, most-needed first."""
    rows = []
    for repository in repositories:
        eco = repository.ecosystem
        hosted = _hosted(repository)
        checked = _checked_versions(repository, all_versions)
        found = {}
        deps = Dependency.objects.filter(version__in=checked, kind__in=kinds).select_related("version__package")
        for d in deps.iterator(chunk_size=2000):
            if eco == NODE and not semver.from_registry(d.specifier):
                continue   # git, file:, URL ...: npm doesn't ask the hub for it
            name, spec = (semver.split_alias(d.name, d.specifier) if eco == NODE else (d.name, d.specifier))
            normalized = normalize_name(eco, name)
            parent = d.version.package
            if normalized == parent.normalized_name or not normalized:
                continue
            versions = hosted.get(normalized)
            if versions and fits(eco, versions, split_extras(spec)[1] if eco == PYTHON else spec):
                continue
            row = found.get(normalized)
            if row is None:
                row = found[normalized] = MissingDependency(
                    repository=repository, name=name, normalized=normalized,
                    status=NO_MATCH if versions else ABSENT, hosted_versions=sorted(set(versions or [])),
                    platform=platform_label(name) if eco == NODE else "")
            row.needs.append(Need(parent.name, d.version.version, spec, d.kind, d.marker))
            row.kinds.add(d.kind)
        rows.extend(found.values())
    # needed everywhere first, then by how many packages need it
    rows.sort(key=lambda r: (r.conditional, -len({n.package for n in r.needs}), r.repository.slug, r.normalized))
    return rows


@dataclass
class PlatformRow:
    package: str
    version: str
    url: str
    cells: dict            # platform -> list of (label, hosted, package name)
    other_hosted: int
    other_total: int

    @property
    def cell_list(self):
        """[(platform, [(variant, hosted, name), ...]), ...] in COMMON_PLATFORMS order (empty: no such build)."""
        return [(p, self.cells.get(p, [])) for p in COMMON_PLATFORMS]

    @property
    def hosted_platforms(self):
        return sum(1 for variants in self.cells.values() if any(h for _, h, _ in variants))


def platform_builds(repositories, all_versions=False):
    """npm packages with two or more platform builds among their optional dependencies."""
    out = []
    for repository in repositories:
        if repository.ecosystem != NODE:
            continue
        hosted = _hosted(repository)
        checked = {v.pk: v for v in _checked_versions(repository, all_versions)}
        optional = defaultdict(list)
        for d in Dependency.objects.filter(version_id__in=checked, kind=Dependency.KIND_OPTIONAL):
            p = platform_of(d.name)
            if p is not None:
                optional[d.version_id].append((d, p))
        for version_id, items in optional.items():
            if len(items) < 2:
                continue
            v = checked[version_id]
            cells, other_hosted, other_total = defaultdict(list), 0, 0
            for d, (plat, abi) in sorted(items, key=lambda x: x[1]):
                versions = hosted.get(normalize_name(NODE, d.name))
                ok = bool(versions) and fits(NODE, versions, d.specifier)
                if plat in COMMON_PLATFORMS:
                    cells[plat].append((abi or plat, ok, d.name))
                else:
                    other_total += 1
                    other_hosted += ok
            out.append(PlatformRow(v.package.name, v.version, v.get_absolute_url(), dict(cells), other_hosted,
                                   other_total))
    out.sort(key=lambda r: r.package)
    return out


def requested_not_hosted(repositories):
    """Recorded requests for packages that are still not hosted."""
    rows = []
    for repository in repositories:
        hosted = set(_hosted(repository))
        for req in MissingRequest.objects.filter(repository=repository):
            if req.normalized_name not in hosted:
                req.platform = platform_label(req.name) if repository.ecosystem == NODE else ""
                rows.append(req)
    rows.sort(key=lambda r: r.last_seen, reverse=True)
    return rows


# ---------------------------------------------------------------- recording

_NPM_NAME = re.compile(r"^(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*$")
_PY_NAME = re.compile(r"^[a-z0-9]([a-z0-9._-]*[a-z0-9])?$", re.IGNORECASE)


def record_request(request, repository, name):
    """Remember that a package manager asked for `name` and the hub doesn't host it."""
    if not identify(request):
        return
    eco = repository.ecosystem
    if not name or len(name) > 214 or not (_NPM_NAME if eco == NODE else _PY_NAME).match(name.lower()):
        return
    normalized = normalize_name(eco, name)
    ua = request.META.get("HTTP_USER_AGENT", "")[:255]
    now = timezone.now()
    for _ in range(2):
        updated = MissingRequest.objects.filter(repository=repository, normalized_name=normalized).update(
            count=F("count") + 1, last_seen=now, last_client=ua)
        if updated:
            return
        try:
            with transaction.atomic():
                MissingRequest.objects.create(repository=repository, name=name, normalized_name=normalized,
                                              count=1, last_seen=now, last_client=ua)
            return
        except IntegrityError:
            continue   # created by a parallel request: count it on the next pass
