# Python & Node Hub

A self-hosted package server for **Python** (wheels and sdists, used with pip and twine) and **Node.js**
(npm packages). It is built with Django and server-rendered templates, with no React or other SPA
framework.

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate          # also creates the "pypi" and "npm" repositories + forum categories
python manage.py createsuperuser
python manage.py runserver 0.0.0.0:8000
```

Then open http://localhost:8000. Log in, go to **API tokens**, create a token, and follow **Docs**
(`/docs/`), which shows copy-paste pip/twine/npm configuration for your server.

Run the tests with `python manage.py test registry`.

## Client configuration (summary)

| Tool | Setting |
|---|---|
| pip | `--index-url http://HOST/pypi/pypi/simple/` (private repos: `https://__token__:<TOKEN>@HOST/pypi/<repo>/simple/`) |
| twine | `--repository-url http://HOST/pypi/pypi/legacy/ -u __token__ -p <TOKEN>` |
| npm | `.npmrc`: `registry=http://HOST/npm/npm/` and `//HOST/npm/npm/:_authToken=<TOKEN>` |
| npm login | `npm login --auth-type=legacy --registry http://HOST/npm/npm/` (issues a 1-year publish token) |

Tested against real clients: twine 7, pip 25, npm 11 (publish, install, scoped packages, dist-tags,
`whoami`, `search`, `login`).

## Features

**Users and authentication**
* Registration (can be closed), login, logout, password change, and password reset by email.
* Account suspension with a reason. A suspended user's sessions are ended and their tokens stop working.
  Logins are refused after too many failures from one IP.
* API tokens with a *read* or *publish* scope. A token can be limited to one repository, can expire, and
  can be revoked. Only a SHA-256 hash is stored; the token itself is shown once. Last use (time and IP)
  is tracked. Admins can issue tokens to users.

**Registries**
* Python: PEP 503 simple index (with `data-requires-python`, yanked files, and `#sha256` links) and a
  twine-compatible upload API. Accepts `.whl` and `.tar.gz`. Metadata and dependencies are read from the
  file itself.
* npm: package documents, tarballs, `npm publish` (including scoped packages and dist-tags), legacy
  login, `whoami`, `ping`, and `search`.
* **Upstream proxy (npm):** a package that is not hosted on the hub is read from `registry.npmjs.org`,
  so `npm install` works for projects with public dependencies. Proxied tarballs stream through the hub,
  so download blocks, the audit log and traffic monitoring apply to them too. A package hosted on the
  hub always takes precedence over the upstream one with the same name (protection against dependency
  confusion). Turn it off per repository by clearing "Upstream URL". For Python, use pip's
  `--extra-index-url` as the fallback instead.
* Multiple repositories per ecosystem. Each can be public or private, has its own upload, download and
  open-publishing switches and storage quota, and its own member roles (read, write, admin).
* Package maintainers (owner or maintainer), yank/deprecate, deleting files, versions or whole packages,
  and browser upload.

**Package dashboard:** browse and search with filters by ecosystem and repository and sorting by
downloads, update time or name. Each package page shows install commands, versions, files with hashes,
dependencies (linked when hosted here), reverse dependencies, maintainers, a 30-day download chart and
related forum topics.

**Administration (`/manage/`, staff only)**
* **Dashboard:** downloads per day split by ecosystem, top packages, top IPs, failed logins, storage and
  open alerts.
* **Traffic monitor:** live per-IP table refreshed every 5 seconds, downloads per minute, and one-click
  *Block* / *Block 24h*.
* **Suspicious traffic detection:** an IP that exceeds N downloads, or N distinct packages, within a
  time window raises an alert. Optionally the IP is blocked automatically for X hours. All thresholds
  are in Settings.
* **IP blocks:** a single IP or a CIDR range, for the whole site or for downloads only, permanent or
  with an expiry.
* **Download prevention** at every level: global switch, per repository, per package (bulk action on a
  selection or on everything matching a filter), per user, and per IP. Anonymous downloads can be
  turned off.
* **Users:** search, create, suspend or reinstate, toggle admin rights, block a user's downloads, reset
  a password, issue or revoke tokens, and see the user's IPs and activity.
* Pages for all tokens, repositories (members and quotas), storage, and import (from PyPI or npm by
  name, or file upload).
* **Audit log:** logins, failures, token events, uploads, rejected uploads, downloads, denied downloads
  and every admin action. Filterable and exportable to CSV.
* Raw database admin at `/django-admin/`.

**Forum:** categories (Announcements is staff-only), topics that can be linked to a package, replies,
editing, removal, and pin/lock by staff.

## Import tool (runs outside the site)

`tools/hub-import/hub_import.py` uses only the Python standard library. It fetches from PyPI or npm into
a bundle folder (optionally with the full dependency tree) and pushes folders to the hub with an API
token, so it also works for air-gapped networks. See [tools/hub-import/README.md](tools/hub-import/README.md).

On the server you can also run:
`python manage.py import_packages --repo pypi --dir /path/to/files` (or `--pypi NAME...` / `--npm NAME...`).

## Configuration

Settings come from environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `HUB_SECRET_KEY` | dev key | **Set in production** |
| `HUB_DEBUG` | `true` | Set `false` in production |
| `HUB_ALLOWED_HOSTS` | `*` | Comma-separated host names |
| `HUB_CSRF_TRUSTED_ORIGINS` | – | e.g. `https://hub.example.com` |
| `HUB_PUBLIC_BASE_URL` | request host | Absolute base for npm tarball URLs behind a proxy |
| `HUB_TRUST_X_FORWARDED_FOR` | `false` | Use the client IP from the proxy header (needed for IP blocking behind nginx and similar) |
| `HUB_STORAGE_DIR` | `./media` | Where package files are stored |
| `HUB_DB_ENGINE` | `sqlite` | `postgres` + `HUB_DB_NAME/USER/PASSWORD/HOST/PORT` |
| `HUB_EMAIL_BACKEND`, `HUB_EMAIL_HOST`, … | console | Password-reset mail (default prints mail to the console) |
| `HUB_NPM_MAX_PUBLISH_MB` | 300 | Max `npm publish` body |

Runtime settings (registration, download switches, monitoring thresholds, auto-block, upload size) are
edited at **Admin → Settings**.

### Production notes
* Run behind a reverse proxy (nginx, IIS) with a WSGI server (`gunicorn hub.wsgi` / `waitress-serve hub.wsgi:application`).
* `python manage.py collectstatic` and serve `staticfiles/` at `/static/`. Do **not** serve the storage
  directory directly: downloads must go through the app so access rules and the audit log apply.
* Use PostgreSQL for multi-user load. Schedule `python manage.py prune_audit --days 365 --downloads-days 90`
  to keep the audit table bounded.
* The default cache is per-process. With several workers, an IP block or settings change can take up to
  ~30 seconds to reach every worker. Configure a shared cache (Redis or Memcached) in
  `hub/settings.py` for instant propagation.

## Project layout

```
hub/        settings, root URLs
core/       site settings, IP blocks, traffic alerts, middleware, home/docs, JSON API
accounts/   custom User (suspension, download block), auth views, profiles
tokens/     API tokens + request authentication (Bearer / Basic __token__)
registry/   repositories, packages, versions, files, dependencies; pip/twine + npm protocol views,
            web UI, publishing/download services, upstream proxy, importers
audit/      audit events + login signal handlers
forum/      categories, topics, posts
console/    admin console (/manage/)
tools/hub-import/   standalone import CLI
```
