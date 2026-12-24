"""Recognise package-manager clients, so downloads can be limited to real pip / npm installs.

Browsers, curl, wget, python-requests, scrapy and similar scripts are refused when the site setting
"Downloads only through package managers" is on. Each client is recognised by the exact shape of the
User-Agent it sends, not by a substring:

    pip   pip/25.0.1 {"installer":{"name":"pip","version":"25.0.1"},"python":"3.12.0",...}
    uv    uv/0.5.0 {"installer":{"name":"uv","version":"0.5.0"},...}
    npm   npm/11.0.0 node/v22.11.0 win32 x64 workspaces/false
    yarn  yarn/1.22.22 npm/? node/v20.11.0 linux x64
    pnpm  pnpm/9.12.0 npm/? node/v20.11.0 darwin arm64
    bun   Bun/1.1.30

A determined scraper can copy a User-Agent, so this works together with the traffic monitor
(Admin -> Traffic), which flags and can auto-block IPs that download many packages.
"""
import json
import re

PYTHON_CLIENTS = {"pip": "pip", "uv": "uv"}
NODE_CLIENTS = {"npm": "npm", "yarn": "Yarn", "pnpm": "pnpm", "bun": "Bun"}
ALL_CLIENTS = {**PYTHON_CLIENTS, **NODE_CLIENTS}
CLIENT_CHOICES = [(k, v) for k, v in ALL_CLIENTS.items()]
DEFAULT_CLIENTS = "pip,npm"

_PY_UA = re.compile(r"^(?P<name>pip|uv)/(?P<version>\d+(?:\.\d+)*\S*) (?P<data>\{.*\})$")
_NODE_UA = {
    "npm": re.compile(r"^npm/\d+\.\d+\.\d+\S* node/v\d+\.\d+\.\d+\S* \S+ \S+"),
    "yarn": re.compile(r"^yarn/\d+\.\d+\.\d+\S* (npm/\S+ )?node/v\d+\.\d+\.\d+\S* \S+ \S+"),
    "pnpm": re.compile(r"^pnpm/\d+\.\d+\.\d+\S* (npm/\S+ )?node/v\d+\.\d+\.\d+\S* \S+ \S+"),
    "bun": re.compile(r"^Bun/\d+\.\d+\.\d+\S*$"),
}


def identify(request):
    """Name of the package manager that sent the request ('pip', 'npm', ...) or None."""
    ua = request.META.get("HTTP_USER_AGENT", "").strip()
    m = _PY_UA.match(ua)
    if m:
        try:
            data = json.loads(m.group("data"))
        except ValueError:
            return None
        installer = data.get("installer") if isinstance(data, dict) else None
        if isinstance(installer, dict) and installer.get("name") == m.group("name") and data.get("python"):
            return m.group("name")
        return None
    for name, pattern in _NODE_UA.items():
        if pattern.match(ua):
            return name
    return None


def parse_allowed(value):
    return [c for c in (p.strip().lower() for p in (value or "").split(",")) if c in ALL_CLIENTS]


def describe(allowed):
    names = [ALL_CLIENTS[c] for c in allowed]
    if not names:
        return "no client"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
