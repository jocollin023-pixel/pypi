#!/usr/bin/env python3
"""hub-import: move packages from public registries into a Python & Node Hub.

Runs outside the hub, needs only the Python 3.8+ standard library.

  fetch   download packages from pypi.org / registry.npmjs.org into a bundle folder
  push    upload a bundle folder (or any folder of package files) to the hub

File types: Python .whl and sdists (.tar.gz, .zip, .tar.bz2, .tar.xz); npm .tgz / .tar.gz tarballs.
.tar.gz/.tgz archives are opened to tell a Python sdist (PKG-INFO, setup.py, pyproject.toml) from an
npm tarball (package.json).
  mirror  fetch + push in one step
  check   verify the hub URL and token

Examples
  python hub_import.py fetch pypi requests "flask==3.0.0" --deps -o bundle
  python hub_import.py fetch pypi -r requirements.txt --deps --pip-args "--platform manylinux2014_x86_64 --python-version 3.12 --only-binary=:all:" -o bundle
  python hub_import.py fetch npm express @types/node@20.11.0 --deps -o bundle
  python hub_import.py push bundle --hub https://hub.example.com --api-key phub_xxx
  python hub_import.py mirror npm lodash --hub https://hub.example.com --api-key phub_xxx --npm-repo npm

The API key can also be given with the HUB_API_KEY environment variable, the URL with HUB_URL.
"""
import argparse
import base64
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

PYPI = os.environ.get("HUB_PYPI_UPSTREAM", "https://pypi.org").rstrip("/")
NPM = os.environ.get("HUB_NPM_UPSTREAM", "https://registry.npmjs.org").rstrip("/")
UA = "hub-import/1.0"
VERBOSE = False


def log(msg):
    print(msg, flush=True)


def debug(msg):
    if VERBOSE:
        print("  · " + msg, flush=True)


# --------------------------------------------------------------------------- HTTP helpers


def http(method, url, data=None, headers=None, timeout=120, retries=3):
    headers = dict(headers or {})
    headers.setdefault("User-Agent", UA)
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()
            if exc.code >= 500 and attempt < retries - 1:
                time.sleep(2 ** attempt)
                continue
            return exc.code, body
        except urllib.error.URLError as exc:
            last = exc
            time.sleep(2 ** attempt)
    raise SystemExit(f"Network error contacting {url}: {last}")


def get_json(url, headers=None):
    status, body = http("GET", url, headers={**(headers or {}), "Accept": "application/json"})
    if status != 200:
        raise LookupError(f"{url} -> HTTP {status}")
    return json.loads(body.decode("utf-8"))


def download(url, dest, expected_sha256=None, expected_sha1=None):
    if os.path.exists(dest):
        debug(f"already downloaded {os.path.basename(dest)}")
        return dest
    status, body = http("GET", url, timeout=600)
    if status != 200:
        raise LookupError(f"download failed {url} -> HTTP {status}")
    if expected_sha256 and hashlib.sha256(body).hexdigest() != expected_sha256:
        raise ValueError(f"sha256 mismatch for {url}")
    if expected_sha1 and hashlib.sha1(body).hexdigest() != expected_sha1:
        raise ValueError(f"sha1 mismatch for {url}")
    tmp = dest + ".part"
    with open(tmp, "wb") as fh:
        fh.write(body)
    os.replace(tmp, dest)
    return dest


# --------------------------------------------------------------------------- versions


def pep440_key(v):
    """Rough PEP 440 ordering without third-party packages."""
    m = re.match(r"^(\d+(?:\.\d+)*)(?:[-_.]?(a|b|rc|alpha|beta|c|pre|preview)[-_.]?(\d*))?"
                 r"(?:[-_.]?(post|rev|r)[-_.]?(\d*))?(?:[-_.]?dev[-_.]?(\d*))?", v.lower())
    if not m:
        return ((0,), 0, 0, 0, 0)
    rel = tuple(int(x) for x in m.group(1).split("."))
    rel = rel + (0,) * (6 - len(rel))
    pre = {"a": 1, "alpha": 1, "b": 2, "beta": 2, "c": 3, "rc": 3, "pre": 3, "preview": 3}.get(m.group(2), 4)
    return (rel, pre, int(m.group(3) or 0), int(m.group(5) or 0) if m.group(4) else -1,
            -1 if m.group(6) is not None else 0)


SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


def parse_semver(v):
    m = SEMVER.match(v.strip())
    if not m:
        return None
    pre = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in m.group(4).split(".")) if m.group(4) else None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), pre


def semver_key(v):
    p = parse_semver(v)
    if p is None:
        return (-1, -1, -1, 0, ())
    return (p[0], p[1], p[2], 0 if p[3] else 1, p[3] or ())


def _partial(s):
    s = s.strip().lstrip("v=")
    core, _, pre = s.split("+")[0].partition("-")
    nums = []
    for p in (core.split(".") if core else [])[:3]:
        if not p.isdigit():  # x, X, * or garbage end the partial version
            break
        nums.append(int(p))
    return nums, (pre or None)


def _cmp_tuple(nums):
    return tuple(nums + [0] * (3 - len(nums)))


def _comparators(rng):
    """Translate one space-separated npm range into [(op, (maj,min,pat))]."""
    out = []
    rng = rng.strip()
    if rng in ("", "*", "x", "X", "latest"):
        return [(">=", (0, 0, 0))]
    hy = re.match(r"^(\S+)\s+-\s+(\S+)$", rng)
    if hy:
        lo, _ = _partial(hy.group(1))
        hi, _ = _partial(hy.group(2))
        out.append((">=", _cmp_tuple(lo)))
        if len(hi) == 3:
            out.append(("<=", tuple(hi)))
        elif hi:
            bumped = hi[:-1] + [hi[-1] + 1]
            out.append(("<", _cmp_tuple(bumped)))
        return out
    for tok in re.findall(r"(?:[<>]=?|=|\^|~>?)?\s*[^\s]+", rng):
        tok = tok.replace(" ", "")
        m = re.match(r"^(<=|>=|<|>|=|\^|~>|~)?(.*)$", tok)
        op, ver = m.group(1) or "", m.group(2)
        nums, _ = _partial(ver)
        if op == "^":
            base = _cmp_tuple(nums)
            if not nums:
                out.append((">=", (0, 0, 0)))
            elif nums[0] > 0 or len(nums) == 1:
                out += [(">=", base), ("<", (nums[0] + 1, 0, 0))]
            elif len(nums) == 2 or nums[1] > 0:
                out += [(">=", base), ("<", (0, nums[1] + 1, 0))]
            else:
                out += [(">=", base), ("<", (0, 0, nums[2] + 1))]
        elif op in ("~", "~>"):
            base = _cmp_tuple(nums)
            if len(nums) >= 2:
                out += [(">=", base), ("<", (nums[0], nums[1] + 1, 0))]
            elif nums:
                out += [(">=", base), ("<", (nums[0] + 1, 0, 0))]
        elif op in (">", ">=", "<", "<="):
            if op == ">" and len(nums) < 3 and nums:
                bumped = nums[:-1] + [nums[-1] + 1]
                out.append((">=", _cmp_tuple(bumped)))
            elif op == "<=" and len(nums) < 3 and nums:
                bumped = nums[:-1] + [nums[-1] + 1]
                out.append(("<", _cmp_tuple(bumped)))
            else:
                out.append((op, _cmp_tuple(nums)))
        else:  # exact or x-range
            if len(nums) == 3:
                out.append(("=", tuple(nums)))
            elif nums:
                bumped = nums[:-1] + [nums[-1] + 1]
                out += [(">=", _cmp_tuple(nums)), ("<", _cmp_tuple(bumped))]
            else:
                out.append((">=", (0, 0, 0)))
    return out


def satisfies(version, rng):
    p = parse_semver(version)
    if p is None:
        return False
    v = p[:3]
    for alt in rng.split("||"):
        comps = _comparators(alt)
        if p[3] is not None:  # prereleases only match an exact version
            if not any(op == "=" and t == v for op, t in comps) and alt.strip() != version:
                continue
        ok = True
        for op, t in comps:
            if (op == "=" and v != t) or (op == ">=" and v < t) or (op == ">" and v <= t) or \
                    (op == "<" and v >= t) or (op == "<=" and v > t):
                ok = False
                break
        if ok:
            return True
    return False


def max_satisfying(versions, rng):
    candidates = [v for v in versions if satisfies(v, rng)]
    return max(candidates, key=semver_key) if candidates else None


# --------------------------------------------------------------------------- fetch: PyPI


def read_requirements(path):
    specs = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith("-"):
                specs.append(line)
    return specs


def fetch_pypi(specs, out_dir, deps=False, all_versions=0, no_sdist=False, no_wheels=False, platform=None,
               pip_args=""):
    target = os.path.join(out_dir, "python")
    os.makedirs(target, exist_ok=True)
    got, failed = [], []
    if deps:
        # pip resolves the full dependency tree for the chosen platform/Python version.
        cmd = [sys.executable, "-m", "pip", "download", "--dest", target, "--index-url", PYPI + "/simple/"]
        cmd += shlex.split(pip_args) if pip_args else []
        if no_wheels:
            cmd += ["--no-binary", ":all:"]
        cmd += specs
        log("Running: " + " ".join(shlex.quote(c) for c in cmd))
        rc = subprocess.call(cmd)
        if rc != 0:
            failed.append(f"pip download exited with {rc}")
        got = [f for f in os.listdir(target) if f.lower().endswith(PYTHON_EXT)]
        return got, failed

    for spec in specs:
        name, _, pinned = spec.partition("==")
        name = re.split(r"[<>=!~\[; ]", name.strip(), maxsplit=1)[0]
        try:
            info = get_json(f"{PYPI}/pypi/{urllib.parse.quote(name)}/json")
        except LookupError as exc:
            failed.append(f"{spec}: {exc}")
            continue
        if pinned:
            versions = [pinned.strip()]
        elif all_versions:
            versions = sorted(info["releases"].keys(), key=pep440_key, reverse=True)[:all_versions]
        else:
            versions = [info["info"]["version"]]
        for ver in versions:
            files = info["releases"].get(ver)
            if files is None:
                failed.append(f"{name}=={ver}: version not found")
                continue
            for f in files:
                fn = f["filename"]
                if f.get("yanked"):
                    continue
                if fn.endswith(".whl"):
                    if no_wheels:
                        continue
                    if platform and platform not in fn and not fn.endswith("-none-any.whl"):
                        continue
                elif fn.lower().endswith(PYTHON_SDIST_EXT):
                    if no_sdist:
                        continue
                else:
                    continue
                try:
                    download(f["url"], os.path.join(target, fn), expected_sha256=f["digests"].get("sha256"))
                    got.append(fn)
                    log(f"  fetched {fn}")
                except (LookupError, ValueError) as exc:
                    failed.append(f"{fn}: {exc}")
    return got, failed


# --------------------------------------------------------------------------- fetch: npm


def npm_doc(name, cache):
    if name not in cache:
        cache[name] = get_json(f"{NPM}/{urllib.parse.quote(name, safe='@')}")
    return cache[name]


def npm_filename(name, version):
    return name.replace("@", "").replace("/", "-") + f"-{version}.tgz"


def fetch_npm(specs, out_dir, deps=False, all_versions=0, include_dev=False, include_peer=True):
    target = os.path.join(out_dir, "npm")
    os.makedirs(target, exist_ok=True)
    cache, seen, got, failed = {}, set(), [], []
    queue = []
    for spec in specs:
        at = spec.rfind("@")
        name, rng = (spec[:at], spec[at + 1:]) if at > 0 else (spec, "latest")
        queue.append((name, rng, all_versions))

    while queue:
        name, rng, many = queue.pop(0)
        try:
            doc = npm_doc(name, cache)
        except LookupError as exc:
            failed.append(f"{name}: {exc}")
            continue
        versions = list((doc.get("versions") or {}).keys())
        tags = doc.get("dist-tags") or {}
        if many:
            wanted = sorted([v for v in versions if parse_semver(v) and not parse_semver(v)[3]],
                            key=semver_key, reverse=True)[:many]
        elif rng in tags:
            wanted = [tags[rng]]
        elif rng in versions:
            wanted = [rng]
        else:
            best = max_satisfying(versions, rng)
            if best is None and rng.startswith(("npm:", "git", "http", "file:", "link:", "workspace:")):
                debug(f"skipping non-registry dependency {name}@{rng}")
                continue
            if best is None:
                failed.append(f"{name}@{rng}: no matching version")
                continue
            wanted = [best]
        for ver in wanted:
            key = f"{name}@{ver}"
            if key in seen:
                continue
            seen.add(key)
            manifest = doc["versions"][ver]
            dist = manifest.get("dist") or {}
            fn = npm_filename(name, ver)
            try:
                download(dist["tarball"], os.path.join(target, fn), expected_sha1=dist.get("shasum"))
                got.append(fn)
                log(f"  fetched {key}")
            except (LookupError, ValueError, KeyError) as exc:
                failed.append(f"{key}: {exc}")
                continue
            if deps:
                fields = ["dependencies", "optionalDependencies"]
                if include_peer:
                    fields.append("peerDependencies")
                if include_dev:
                    fields.append("devDependencies")
                for field in fields:
                    for dep, dep_rng in (manifest.get(field) or {}).items():
                        if dep_rng.startswith("npm:"):  # alias: npm:real-name@range
                            real = dep_rng[4:]
                            at = real.rfind("@")
                            dep, dep_rng = (real[:at], real[at + 1:]) if at > 0 else (real, "latest")
                        queue.append((dep, dep_rng, 0))
    return got, failed


# --------------------------------------------------------------------------- push


def multipart(fields, files):
    boundary = "----hubimport" + uuid.uuid4().hex
    buf = io.BytesIO()
    for k, v in fields:
        buf.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n".encode())
        buf.write(str(v).encode("utf-8") + b"\r\n")
    for k, filename, data in files:
        buf.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{filename}\"\r\n"
                  "Content-Type: application/octet-stream\r\n\r\n".encode())
        buf.write(data + b"\r\n")
    buf.write(f"--{boundary}--\r\n".encode())
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


PYTHON_SDIST_EXT = (".tar.gz", ".zip", ".tar.bz2", ".tar.xz", ".tgz")
PYTHON_EXT = (".whl",) + PYTHON_SDIST_EXT
NODE_EXT = (".tgz", ".tar.gz")
PYTHON_MARKERS = {"PKG-INFO", "setup.py", "setup.cfg", "pyproject.toml"}


def package_ext(fn):
    low = fn.lower()
    for ext in sorted(set(PYTHON_EXT + NODE_EXT), key=len, reverse=True):
        if low.endswith(ext):
            return ext
    return ""


def detect_ecosystem(path):
    """'python', 'node' or None. Ambiguous .tar.gz/.tgz archives are opened and inspected."""
    ext = package_ext(os.path.basename(path))
    if not ext:
        return None
    if ext not in (".tar.gz", ".tgz"):
        return "python"
    try:
        with tarfile.open(path, mode="r:*") as tf:
            names = {m.name.lstrip("./").split("/", 1)[-1] for m in tf
                     if m.isfile() and m.name.lstrip("./").count("/") == 1}
        if names & PYTHON_MARKERS:
            return "python"
        if "package.json" in names:
            return "node"
    except (tarfile.TarError, OSError, EOFError):
        pass
    return "node" if ext == ".tgz" else "python"


def parse_python_filename(fn):
    ext = package_ext(fn)
    if ext == ".whl":
        parts = fn[:-4].split("-")
        return parts[0], parts[1], "bdist_wheel", parts[-3]
    stem = fn[: -len(ext)]
    name, ver = stem.rsplit("-", 1)
    return name, ver, "sdist", "source"


def push_python(path, hub, token, repo):
    fn = os.path.basename(path)
    with open(path, "rb") as fh:
        data = fh.read()
    name, version, filetype, pyver = parse_python_filename(fn)
    body, ctype = multipart(
        [(":action", "file_upload"), ("protocol_version", "1"), ("name", name), ("version", version),
         ("filetype", filetype), ("pyversion", pyver), ("metadata_version", "2.1"),
         ("sha256_digest", hashlib.sha256(data).hexdigest())],
        [("content", fn, data)],
    )
    auth = base64.b64encode(f"__token__:{token}".encode()).decode()
    status, resp = http("POST", f"{hub}/python/{repo}/legacy/", data=body,
                        headers={"Content-Type": ctype, "Authorization": f"Basic {auth}"}, retries=1, timeout=600)
    return status, resp.decode("utf-8", "replace").strip()


def read_package_json(data):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        members = sorted((m for m in tf.getmembers() if m.isfile() and m.name.endswith("/package.json")),
                         key=lambda m: m.name.count("/"))
        for m in members:
            if m.name.count("/") == 1:
                return json.loads(tf.extractfile(m).read().decode("utf-8"))
    raise ValueError("no package/package.json in tarball")


def push_npm(path, hub, token, repo):
    with open(path, "rb") as fh:
        data = fh.read()
    manifest = read_package_json(data)
    name, version = manifest["name"], manifest["version"]
    shasum = hashlib.sha1(data).hexdigest()
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    manifest = {k: v for k, v in manifest.items() if not k.startswith("_")}
    manifest.update({"_id": f"{name}@{version}", "dist": {"shasum": shasum, "integrity": integrity}})
    attachment = f"{name}-{version}.tgz"
    doc = {
        "_id": name, "name": name, "description": manifest.get("description", ""),
        "dist-tags": {}, "versions": {version: manifest},
        "_attachments": {attachment: {"content_type": "application/octet-stream",
                                      "data": base64.b64encode(data).decode(), "length": len(data)}},
    }
    url = f"{hub}/node/{repo}/{urllib.parse.quote(name, safe='@')}"
    status, resp = http("PUT", url, data=json.dumps(doc).encode(), retries=1, timeout=600,
                        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    text = resp.decode("utf-8", "replace").strip()
    try:
        text = json.loads(text).get("error") or text
    except ValueError:
        pass
    return status, f"{name}@{version}: {text}"


def push_dir(directory, hub, token, pypi_repo, npm_repo):
    ok = skipped = failed = 0
    files = []
    for root, _, names in os.walk(directory):
        for n in sorted(names):
            files.append(os.path.join(root, n))
    for path in files:
        fn = os.path.basename(path)
        eco = detect_ecosystem(path)
        if eco == "python":
            if not pypi_repo:
                continue
            status, text = push_python(path, hub, token, pypi_repo)
        elif eco == "node":
            if not npm_repo:
                continue
            try:
                status, text = push_npm(path, hub, token, npm_repo)
            except (ValueError, tarfile.TarError, KeyError) as exc:
                status, text = 0, str(exc)
        else:
            continue
        low = text.lower()
        if status in (200, 201):
            ok += 1
            log(f"  OK    {fn}")
        elif status in (400, 403, 409) and ("already exist" in low or "previously published" in low):
            skipped += 1
            log(f"  SKIP  {fn} (already on the hub)")
        else:
            failed += 1
            log(f"  FAIL  {fn}: HTTP {status} {text[:200]}")
            if status == 401:
                raise SystemExit("Authentication failed: check the API key (it needs the 'publish' scope).")
    log(f"\nPushed {ok}, skipped {skipped}, failed {failed}")
    return failed == 0


# --------------------------------------------------------------------------- CLI


def write_manifest(out_dir, eco, got, failed):
    path = os.path.join(out_dir, "manifest.json")
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    data.setdefault(eco, [])
    data[eco] = sorted(set(data[eco]) | set(got))
    data["generated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    log(f"\nFetched {len(got)} file(s) into {out_dir}" + (f", {len(failed)} problem(s):" if failed else ""))
    for f in failed:
        log(f"  ! {f}")


def do_fetch(args, out_dir):
    specs = list(args.packages)
    if getattr(args, "requirements", None):
        specs += read_requirements(args.requirements)
    if not specs:
        raise SystemExit("Nothing to fetch: give package names or -r FILE")
    if args.ecosystem == "pypi":
        got, failed = fetch_pypi(specs, out_dir, deps=args.deps, all_versions=args.all_versions,
                                 no_sdist=args.no_sdist, no_wheels=args.no_wheels, platform=args.platform,
                                 pip_args=args.pip_args)
    else:
        got, failed = fetch_npm(specs, out_dir, deps=args.deps, all_versions=args.all_versions,
                                include_dev=args.dev, include_peer=not args.no_peer)
    write_manifest(out_dir, args.ecosystem, got, failed)
    return not failed


def hub_args(p):
    p.add_argument("--hub", default=os.environ.get("HUB_URL"), help="Hub base URL, e.g. https://hub.example.com")
    p.add_argument("--api-key", "--token", dest="token", metavar="API_KEY", default=os.environ.get("HUB_API_KEY") or os.environ.get("HUB_TOKEN"),
                   help="API key with the publish scope (--token still works)")
    p.add_argument("--pypi-repo", default="pypi", help="Target Python repository slug (default: pypi)")
    p.add_argument("--npm-repo", default="npm", help="Target npm repository slug (default: npm)")


def fetch_args(p):
    p.add_argument("ecosystem", choices=["pypi", "npm"])
    p.add_argument("packages", nargs="*", help="pypi: name or name==version · npm: name, name@version or name@range")
    p.add_argument("-r", "--requirements", help="(pypi) read specs from a requirements file")
    p.add_argument("--deps", action="store_true", help="also fetch dependencies (pypi uses 'pip download')")
    p.add_argument("--all-versions", type=int, default=0, metavar="N", help="fetch the newest N versions")
    p.add_argument("--no-sdist", action="store_true", help="(pypi) skip source distributions")
    p.add_argument("--no-wheels", action="store_true", help="(pypi) skip wheels")
    p.add_argument("--platform", help="(pypi, without --deps) only wheels whose name contains this, e.g. win_amd64")
    p.add_argument("--pip-args", default="", help="(pypi --deps) extra arguments for pip download")
    p.add_argument("--dev", action="store_true", help="(npm --deps) include devDependencies")
    p.add_argument("--no-peer", action="store_true", help="(npm --deps) skip peerDependencies")


def require_hub(args):
    if not args.hub or not args.token:
        raise SystemExit("--hub and --api-key are required (or set HUB_URL / HUB_API_KEY)")
    args.hub = args.hub.rstrip("/")


def main(argv=None):
    global VERBOSE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("fetch", help="download packages from upstream into a bundle folder")
    fetch_args(p)
    p.add_argument("-o", "--out", default="bundle", help="output folder (default: bundle)")

    p = sub.add_parser("push", help="upload a folder of packages to the hub")
    p.add_argument("directory")
    hub_args(p)

    p = sub.add_parser("mirror", help="fetch from upstream and push to the hub")
    fetch_args(p)
    hub_args(p)
    p.add_argument("--keep", help="keep downloaded files in this folder instead of a temporary one")

    p = sub.add_parser("check", help="verify hub URL and API key")
    hub_args(p)

    args = ap.parse_args(argv)
    VERBOSE = args.verbose

    if args.cmd == "fetch":
        return 0 if do_fetch(args, args.out) else 1
    if args.cmd == "push":
        require_hub(args)
        return 0 if push_dir(args.directory, args.hub, args.token, args.pypi_repo, args.npm_repo) else 1
    if args.cmd == "mirror":
        require_hub(args)
        if args.keep:
            os.makedirs(args.keep, exist_ok=True)
            fetched = do_fetch(args, args.keep)
            pushed = push_dir(args.keep, args.hub, args.token,
                              args.pypi_repo if args.ecosystem == "pypi" else None,
                              args.npm_repo if args.ecosystem == "npm" else None)
        else:
            with tempfile.TemporaryDirectory() as tmp:
                fetched = do_fetch(args, tmp)
                pushed = push_dir(tmp, args.hub, args.token,
                                  args.pypi_repo if args.ecosystem == "pypi" else None,
                                  args.npm_repo if args.ecosystem == "npm" else None)
        return 0 if fetched and pushed else 1
    if args.cmd == "check":
        require_hub(args)
        headers = {"Authorization": f"Bearer {args.token}"}
        try:
            me = get_json(f"{args.hub}/api/v1/whoami/", headers)
            repos = get_json(f"{args.hub}/api/v1/repositories/", headers)
        except LookupError as exc:
            raise SystemExit(f"Check failed: {exc}")
        tok = me.get("token") or {}
        log(f"Authenticated as {me['username']}{' (admin)' if me.get('is_staff') else ''}; "
            f"API key scope: {tok.get('scope')}, repository: {tok.get('repository') or 'all'}, "
            f"expires: {tok.get('expires_at') or 'never'}")
        for r in repos["repositories"]:
            log(f"  {r['slug']:<16} {r['ecosystem']:<7} uploads={'on' if r['allow_uploads'] else 'off'}  {r['url']}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
