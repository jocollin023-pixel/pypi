"""Version ordering for Python (PEP 440) and npm (semver)."""
import re

from packaging.version import InvalidVersion, Version

_SEMVER = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)


def semver_key(v):
    m = _SEMVER.match(v.strip())
    if not m:
        return (0, 0, 0, 0, (), v)
    major, minor, patch, pre = m.groups()
    if pre is None:
        pre_key = (1, ())
    else:
        parts = []
        for p in pre.split("."):
            parts.append((0, int(p), "") if p.isdigit() else (1, 0, p))
        pre_key = (0, tuple(parts))
    return (1, int(major), int(minor), int(patch), pre_key, "")


def is_semver_prerelease(v):
    m = _SEMVER.match(v.strip())
    return bool(m and m.group(4))


def pep440_key(v):
    try:
        return (1, Version(v))
    except InvalidVersion:
        return (0, v)


def _key_func(ecosystem):
    if ecosystem == "python":
        def key(obj):
            k = pep440_key(_v(obj))
            # InvalidVersion keys compare strings; keep tuples comparable.
            return (k[0], k[1] if k[0] else Version("0"), "" if k[0] else k[1])
        return key
    return lambda obj: semver_key(_v(obj))


def _v(obj):
    return obj if isinstance(obj, str) else obj.version


def sort_versions(items, ecosystem, reverse=False):
    return sorted(items, key=_key_func(ecosystem), reverse=reverse)


def is_prerelease(version, ecosystem):
    if ecosystem == "python":
        try:
            return Version(version).is_prerelease
        except InvalidVersion:
            return False
    return is_semver_prerelease(version)


def latest(items, ecosystem):
    """Highest non-prerelease, non-yanked version; falls back to the highest overall."""
    if not items:
        return None
    ordered = sort_versions(items, ecosystem, reverse=True)
    for obj in ordered:
        if not is_prerelease(_v(obj), ecosystem) and not getattr(obj, "yanked", False):
            return obj
    return ordered[0]
