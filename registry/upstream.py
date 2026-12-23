"""Read-through proxy to an upstream npm registry for packages that are not hosted locally."""
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.core.cache import cache

logger = logging.getLogger("hub.upstream")
TIMEOUT = 20
CACHE_SECONDS = 300
ACCEPT = "application/vnd.npm.install-v1+json; q=1.0, application/json; q=0.8"


class UpstreamError(Exception):
    pass


def _cache_key(repository, name):
    return f"npm-upstream:{repository.pk}:{name}"


def fetch_packument(repository, name):
    """Upstream package document, or None when upstream says 404. Cached for a few minutes."""
    if not repository.upstream_url:
        return None
    key = _cache_key(repository, name)
    doc = cache.get(key)
    if doc is not None:
        return doc or None  # {} caches a 404
    url = f"{repository.upstream_url.rstrip('/')}/{urllib.parse.quote(name, safe='@')}"
    req = urllib.request.Request(url, headers={"Accept": ACCEPT, "User-Agent": "py-node-hub-proxy/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            cache.set(key, {}, CACHE_SECONDS)
            return None
        raise UpstreamError(f"upstream returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        logger.warning("Upstream fetch failed for %s: %s", name, exc)
        raise UpstreamError("upstream registry unreachable") from exc
    cache.set(key, doc, CACHE_SECONDS)
    return doc


def tarball_filename(url):
    return urllib.parse.urlparse(url).path.rsplit("/", 1)[-1]


def rewrite_packument(doc, tarball_url_for):
    """Point every dist.tarball at the hub so downloads pass through access checks."""
    doc = dict(doc)
    versions = {}
    for ver, manifest in (doc.get("versions") or {}).items():
        manifest = dict(manifest)
        dist = dict(manifest.get("dist") or {})
        if dist.get("tarball"):
            dist["tarball"] = tarball_url_for(tarball_filename(dist["tarball"]))
        manifest["dist"] = dist
        versions[ver] = manifest
    doc["versions"] = versions
    return doc


def find_tarball(doc, filename):
    """(version, upstream_url) for a tarball file name in an upstream packument."""
    for ver, manifest in (doc.get("versions") or {}).items():
        url = (manifest.get("dist") or {}).get("tarball", "")
        if url and tarball_filename(url) == filename:
            return ver, url
    return None, None


def open_tarball(url):
    req = urllib.request.Request(url, headers={"User-Agent": "py-node-hub-proxy/1.0"})
    try:
        return urllib.request.urlopen(req, timeout=60)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise UpstreamError(f"cannot download tarball from upstream: {exc}") from exc
