"""npm version ranges (the subset of node-semver that package.json files use).

    satisfies("1.4.2", "^1.2.0")            -> True
    satisfies("2.0.0", ">=1.2.7 <2.0.0")    -> False
    satisfies("1.2.3", "1.x || >=3")        -> True
    satisfies("1.0.0", "github:user/repo")  -> None   (not a version range: can't tell)

Supported: exact versions, x-ranges (1, 1.x, 1.2.*), *, ^, ~, ~>, comparators (< <= > >= =), hyphen ranges
(1.2 - 2.3.4), "||" unions and space-separated intersections. As in npm, a pre-release version (1.3.0-beta.1)
only matches a range that names a pre-release of the same major.minor.patch.
"""
import re

_VERSION = re.compile(r"^\s*[v=]*(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$")
_PARTIAL = re.compile(r"^[v=]*(\d+|[xX*])(?:\.(\d+|[xX*]))?(?:\.(\d+|[xX*]))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")
_OPS = re.compile(r"(<=|>=|<|>|=|\^|~>|~)\s+")
_NOT_A_RANGE = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|[\w.-]+/[\w.-]+)", re.IGNORECASE)  # git:, file:, npm:, user/repo


def parse(version):
    """(major, minor, patch, prerelease tuple) or None."""
    m = _VERSION.match(version or "")
    if not m:
        return None
    pre = tuple(int(p) if p.isdigit() else p for p in m.group(4).split(".")) if m.group(4) else ()
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), pre


def _cmp_pre(a, b):
    if a == b:
        return 0
    if not a:
        return 1      # a release sorts after its pre-releases
    if not b:
        return -1
    for x, y in zip(a, b):
        if x == y:
            continue
        if isinstance(x, int) and isinstance(y, int):
            return -1 if x < y else 1
        if isinstance(x, int):
            return -1  # numeric identifiers sort before alphanumeric ones
        if isinstance(y, int):
            return 1
        return -1 if x < y else 1
    return -1 if len(a) < len(b) else 1


def compare(a, b):
    if a[:3] != b[:3]:
        return -1 if a[:3] < b[:3] else 1
    return _cmp_pre(a[3], b[3])


_LOWEST = ("0",)  # "-0": the lowest possible pre-release, used for exclusive upper bounds


class _Comparator:
    __slots__ = ("op", "version", "explicit_pre")

    def __init__(self, op, version, explicit_pre=False):
        self.op, self.version, self.explicit_pre = op, version, explicit_pre

    def test(self, v):
        c = compare(v, self.version)
        return {"<": c < 0, "<=": c <= 0, ">": c > 0, ">=": c >= 0, "=": c == 0}[self.op]


def _num(x):
    return None if x is None or x in ("x", "X", "*") else int(x)


def _expand(token):
    """One range token -> list of comparators, or None if it isn't one."""
    op = ""
    for candidate in ("<=", ">=", "~>", "<", ">", "=", "^", "~"):
        if token.startswith(candidate):
            op, token = candidate, token[len(candidate):]
            break
    if token in ("", "*", "x", "X") and op in ("", "=", ">=", "^", "~", "~>"):
        return []
    m = _PARTIAL.match(token)
    if not m:
        return None
    major, minor, patch = _num(m.group(1)), _num(m.group(2)), _num(m.group(3))
    pre = tuple(int(p) if p.isdigit() else p for p in m.group(4).split(".")) if m.group(4) else ()
    explicit = bool(pre)
    if major is None:
        return [] if op in ("", "=", ">=", "<=", "^", "~", "~>") else [_Comparator("<", (0, 0, 0, _LOWEST))]
    lo = (major, minor or 0, patch or 0, pre)
    if op in ("^",):
        if major > 0 or minor is None:
            hi = (major + 1, 0, 0, _LOWEST)
        elif minor > 0 or patch is None:
            hi = (0, minor + 1, 0, _LOWEST)
        else:
            hi = (0, 0, patch + 1, _LOWEST)
        return [_Comparator(">=", lo, explicit), _Comparator("<", hi)]
    if op in ("~", "~>"):
        hi = (major + 1, 0, 0, _LOWEST) if minor is None else (major, minor + 1, 0, _LOWEST)
        return [_Comparator(">=", lo, explicit), _Comparator("<", hi)]
    partial_hi = None
    if minor is None:
        partial_hi = (major + 1, 0, 0, _LOWEST)
    elif patch is None:
        partial_hi = (major, minor + 1, 0, _LOWEST)
    if op in ("", "="):
        if partial_hi:
            return [_Comparator(">=", lo), _Comparator("<", partial_hi)]
        return [_Comparator("=", lo, explicit)]
    if op == ">":
        return [_Comparator(">=", partial_hi)] if partial_hi else [_Comparator(">", lo, explicit)]
    if op == "<=":
        return [_Comparator("<", partial_hi)] if partial_hi else [_Comparator("<=", lo, explicit)]
    return [_Comparator(op, lo, explicit)]   # >= or <


def _parse_set(text):
    text = text.strip()
    hyphen = re.match(r"^(\S+)\s+-\s+(\S+)$", text)
    if hyphen:
        lo, hi = _expand(">=" + hyphen.group(1)), _expand("<=" + hyphen.group(2))
        return None if lo is None or hi is None else lo + hi
    comparators = []
    for token in _OPS.sub(r"\1", text).split():
        expanded = _expand(token)
        if expanded is None:
            return None
        comparators += expanded
    return comparators


def satisfies(version, spec):
    """True / False, or None when `spec` is not a version range (a tag, a git or file URL, ...) or
    `version` is not a semantic version."""
    v = parse(version)
    spec = (spec or "").strip()
    if v is None or _NOT_A_RANGE.match(spec):
        return None
    sets = [_parse_set(part) for part in spec.split("||")]
    if any(s is None for s in sets):
        return None
    for comparators in sets:
        if not all(c.test(v) for c in comparators):
            continue
        if v[3] and not any(c.explicit_pre and c.version[:3] == v[:3] for c in comparators):
            continue
        return True
    return False


def from_registry(spec):
    """False for dependencies npm doesn't get from a registry: git / GitHub, file:, link:, workspace:, URLs."""
    spec = (spec or "").strip()
    return spec.startswith("npm:") or not _NOT_A_RANGE.match(spec)


def split_alias(name, spec):
    """npm aliases ("my-name": "npm:real-name@^1.0") -> (real name, range); other specs unchanged."""
    if (spec or "").startswith("npm:"):
        target = spec[4:]
        at = target.rfind("@")
        if at > 0:
            return target[:at], target[at + 1:]
        return target, ""
    return name, spec
