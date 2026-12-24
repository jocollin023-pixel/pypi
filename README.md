# Python & Node Hub

A self-hosted, **offline** package server for **Python** (wheels and sdists, used with pip and twine)
and **Node.js** (npm packages). It is built with Django, server-rendered templates and MySQL, with no
React or other SPA framework.

The hub never connects to pypi.org or npmjs.com. It serves only packages that have been uploaded or
imported into it. Packages from the public registries are brought in with the separate import tool,
which runs on a machine with internet access (see below).

## Quick start

Requires **MySQL 8.0.11+** (8.4 LTS recommended). Create the database and a user:

```sql
CREATE DATABASE pynodehub CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'pynodehub'@'localhost' IDENTIFIED BY 'choose-a-password';
GRANT ALL PRIVILEGES ON pynodehub.* TO 'pynodehub'@'localhost';
-- only needed to run the test suite (Django creates and drops test_pynodehub):
GRANT ALL PRIVILEGES ON test_pynodehub.* TO 'pynodehub'@'localhost';
```

Then:

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt   # includes mysqlclient (prebuilt wheels on Windows)
copy .env.example .env           # Linux/macOS: cp .env.example .env — then set HUB_DB_PASSWORD in .env
python manage.py migrate          # also creates the "pypi" and "npm" repositories + forum categories
python manage.py createsuperuser
python manage.py runserver 0.0.0.0:8000
```

Then open http://localhost:8000. Log in, go to **API keys**, create a key, and follow **Docs**
(`/docs/`), which shows copy-paste pip/twine/npm configuration for your server.

Run the tests with `python manage.py test registry` (this needs the `test_pynodehub` grant above).

## Client configuration (summary)

Addresses are `/python/<repo>/` (pip, twine) and `/node/<repo>/` (npm); the default repositories are
`pypi` and `npm`. The old `/pypi/<repo>/` and `/npm/<repo>/` addresses still work. The hub's **Docs**
page has a *Set up your computer* section with ready-to-paste Windows (PowerShell) and Linux (bash)
commands (`pip config set`, `npm config set`, virtual environments) filled in with the hub's address.

| Tool | Setting |
|---|---|
| pip | `--index-url http://HOST/python/pypi/simple/` (when an API key is required: `https://__token__:<API_KEY>@HOST/python/<repo>/simple/`). Don't add `--extra-index-url`. |
| twine | `--repository-url http://HOST/python/pypi/legacy/ -u __token__ -p <API_KEY>` |
| npm | `.npmrc`: `registry=http://HOST/node/npm/`, plus `//HOST/node/npm/:_authToken=<API_KEY>` when an API key is required or to publish |
| npm login | `npm login --auth-type=legacy --registry http://HOST/node/npm/` (issues a publish API key valid for 1 year) |

Tested against real clients: twine 7, pip 25, npm 11 (publish, install, scoped packages, dist-tags,
`whoami`, `search`, `login`).

## Features

**Users and authentication**
* **Admins choose whether authentication is required** (Admin → Settings → Authentication):
  *Public* (anyone can browse and download), *Login required to download* (browsing stays public), or
  *Login required for everything* (web pages redirect to login; pip and npm need an API key).
  Private repositories always require authentication.
* **Admins choose whether installing needs an API key** (Admin → Settings → *Require API key to
  install*). When it's on, pip and npm must send an API key (any scope) for indexes, package documents and
  downloads; a browser login doesn't count. Web pages are unaffected, because the authentication setting
  controls those. A key is also needed when the authentication setting requires login for downloads, and
  for private repositories. The Getting started page and each package's install box follow this: they
  show commands with `<API_KEY>` and steps to create one when a key is needed, and plain commands
  without any key otherwise.
* **Downloads only through package managers** (Admin → Settings): package files can then only be
  downloaded by pip / npm installs. The allowed clients are configurable (pip, uv, npm, Yarn, pnpm, Bun),
  and each is recognised by the exact format of its User-Agent. Browsers, curl, wget, python-requests,
  Scrapy and other scripts get 403, and the attempt is logged as `download_denied`. Package pages hide
  their Download buttons (admins keep them). A scraper can fake a User-Agent, so keep traffic monitoring
  and auto-block on as well.
* **Admin control of user uploads**: optional upload approval (Admin → Settings → *Upload approval*: off,
  new packages only, or every upload). Pending uploads are hidden from pip, npm and the site until an
  admin approves or rejects them on **Admin → Approvals**. Admins can also block uploads per user (user
  page → *Block uploads*), filter **Packages** by owner / uploader or pending status, and open any user's
  package to yank, delete, rename or change maintainers.
* **Markdown** in package descriptions (READMEs) and forum posts: tables, fenced code, task lists and
  bare links. Output is sanitised with nh3, so scripts, event handlers and `javascript:` links are
  removed. The forum editor has a Preview tab. reStructuredText descriptions are rendered with docutils
  (file inclusion and raw HTML disabled, then sanitised the same way); plain-text descriptions are shown as
  written.
* Registration (can be closed) asks for a **user ID**, a **name** and a **phone number**. The user ID is
  the account's identity (used to log in and shown on packages and posts) and may contain only English
  letters and numbers. Accounts have no email address: a user who forgets their password asks an
  administrator to set a new one (Admin → Users → the user → *Set password*). Phone numbers are shown
  only to the user and to administrators.
* Profile pictures: PNG, JPEG, GIF or WebP up to 5 MB, cropped to a square, resized to 256 px and
  re-encoded as WebP (metadata such as GPS location is dropped). Shown in the top bar, on profiles,
  in the forum and in the home page's Top contributors list. Requires Pillow.
* Home page: **Top contributors** (users with the most approved uploads) and **Packages over time**,
  a chart of the running total of Python and Node packages, with hover details and a table view.
* Account suspension with a reason. A suspended user's sessions are ended and their API keys stop working.
  Logins are refused after too many failures from one IP.
* API keys with a *read* or *publish* scope. A key can be limited to one repository, can expire, and
  can be revoked. Only a SHA-256 hash is stored; the key itself is shown once. Last use (time and IP)
  is tracked. Admins can issue API keys to users.

**Registries**
* Python: PEP 503 simple index (with `data-requires-python`, yanked files, and `#sha256` links) and a
  twine-compatible upload API. Accepts `.whl` and `.tar.gz`. Metadata and dependencies are read from the
  file itself.
* npm: package documents, tarballs, `npm publish` (including scoped packages and dist-tags), legacy
  login, `whoami`, `ping`, and `search`.
* **Offline only:** a package that hasn't been imported returns 404, and nothing is fetched from the
  internet. Every dependency of a package must be imported as well. `hub_import.py fetch --deps` collects
  whole dependency trees.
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
  selection or on everything matching a filter), per user, and per IP.
* **Users:** search, create, suspend or reinstate, toggle admin rights, block a user's downloads, reset
  a password, issue or revoke API keys, and see the user's IPs and activity.
* Pages for all API keys, repositories (members and quotas), storage, and import (upload package files).
* **Audit log:** logins, failures, API key events, uploads, rejected uploads, downloads, denied downloads
  and every admin action. Filterable and exportable to CSV.
* Raw database admin at `/django-admin/`.

**Forum:** categories (Announcements is staff-only), topics that can be linked to a package, replies,
editing, removal, and pin/lock by staff.

## Getting packages in: the offline import tool

`tools/hub-import/hub_import.py` uses only the Python standard library and runs **outside** the site:

1. On a machine with internet access, `fetch` packages from PyPI or npm into a bundle folder,
   optionally with the full dependency tree.
2. Carry the folder into the hub's network.
3. `push` it to the hub over HTTP with an API key, **or** copy it onto the server and import it
   from local storage (below).

Admins can also upload files on **Admin → Import packages**. See
[tools/hub-import/README.md](tools/hub-import/README.md).

## Package file types

| Ecosystem | Type | Extensions |
|---|---|---|
| Python | wheel | `.whl` |
| Python | source distribution (sdist) | `.tar.gz`, `.zip`, `.tar.bz2`, `.tar.xz` (and `.tgz`) |
| Node | npm tarball | `.tgz`, `.tar.gz` |

`.tar.gz` and `.tgz` are used by both ecosystems, so the hub opens these archives to decide: a top-level
`PKG-INFO`, `setup.py`, `setup.cfg` or `pyproject.toml` means a Python sdist, and a top-level
`package.json` means an npm tarball. The Python markers win, because many Python projects also include a
`package.json` for front-end code. A file uploaded to the wrong kind of repository is rejected with a
message saying where it belongs. npm tarballs are always served to npm as `<name>-<version>.tgz`,
whatever their original file name. The same rules apply to uploads, twine, admin imports, the import
folder and `tools/hub-import`.

## Invalid package names

Some packages have names the hub would otherwise reject. Examples are old npm packages with capital
letters (`JSONStream`) or characters npm no longer allows, and Python files with a wrong file name. pip
only finds a Python file if its name follows `{name}-{version}-{python}-{abi}-{platform}.whl` or
`{name}-{version}.tar.gz` and matches the metadata inside the file. With **Admin → Settings → Rename invalid names** on (the default), these are stored
under a corrected valid name instead of being rejected:

| Case | Stored as |
|---|---|
| npm `JSONStream` | `jsonstream` |
| npm `My Pkg!` | `my-pkg` |
| Python `annotated_doc.whl` (no version or tags in the name) | `annotated_doc-0.0.4-py3-none-any.whl`, using the name, version and tags read from inside the wheel |
| Python `annotated_doc.tar.gz` | `annotated_doc-0.0.4.tar.gz` |
| Python file whose name or version differs from its metadata | file renamed to match the metadata |
| Python `bad name!-1.0.tar.gz` | project `bad-name`, file `bad_name-1.0.tar.gz` |

The original name is kept on the package page. npm requests for the original name still resolve, so
projects that depend on `JSONStream` keep installing. Each rename is noted in the import log, the upload
message and the audit log (`package_renamed`). Turn the setting off to reject such packages instead.

Administrators can also rename any package on its **Manage** page. Python file names are rewritten to
the new name. npm tarballs are served as `<new-name>-<version>.tgz`, and the old name remains an alias.

## Importing from local storage (no upload)

Package files already on the server are imported straight from disk; nothing goes through HTTP.

1. Copy files (any folder layout, e.g. a `fetch` bundle) into the import folder, `./import` by default
   (`HUB_IMPORT_DIR`). Python files go to a Python repository and npm tarballs to an npm repository
   (see *Package file types*).
2. Open **Admin → Import packages → Import from server folder**. It lists every file with its package
   name, version and whether it is already in the hub. Choose the target repositories, what to do with
   each processed file (move to `import/_imported/<date-time>/`, leave in place, or delete), then
   **Import selected** or **Import all**. Failed files always stay where they are.
3. The import runs in the background and its job page shows live progress: a progress bar, the item being
   processed, the counts and the log. You can leave the page; the import goes on. A job that stops making
   progress for 10 minutes (for example because the server was restarted) is shown as *stalled*; run the
   import again to pick up the remaining files.

Or from the command line, with any folder:

```
python manage.py import_packages --list                    # preview HUB_IMPORT_DIR
python manage.py import_packages --after move              # import everything in HUB_IMPORT_DIR
python manage.py import_packages --dir D:\bundle           # any folder; pypi / npm repositories
python manage.py import_packages --dir D:\bundle --pypi-repo internal-py --npm-repo internal-npm
python manage.py import_packages --dir D:\bundle\python --repo pypi   # one repository only
python manage.py import_packages --dir C:\project\node_modules         # installed npm packages
```

**Uploading installed npm packages.** Any signed-in user can do this on **Upload** → *Or installed npm
packages*, and admins can also do it on Admin → Import packages. Either way, choose a whole folder from your
computer (for example a project's `node_modules`). The browser finds the packages with the same rules as below,
packs each one like `npm pack` and uploads the tarballs, so the server never receives loose files. Choose an
npm repository. On the Upload page each package gets its own result row, and packages that are already on the
hub are listed as *already on the hub* instead of failing. A new version of a package that someone else owns
(say `cookie` 0.7.2 when the hub has the admin's `cookie` 1.1.1) is not refused: it is stored as waiting for
approval and listed on **Admin → Approvals** with a *not a maintainer* mark, whatever the approval policy.
Approving it publishes it; rejecting it deletes it; the uploader does not become a maintainer. This applies to
the Upload page only (files and folders): `twine` and `npm publish` still answer 403 to non-maintainers, and
files are never added to an existing version this way. Getting started → *Upload from the browser* explains it
for users.

**Installed npm packages.** Besides `.tgz` files, the import takes installed (unpacked) npm packages: point
it at a `node_modules` folder, a project folder, or a folder of unpacked package folders. Every folder with
a `package.json` that has a name and version (and is not `"private": true`) is packed the way `npm pack`
does and imported, including dependencies nested in `node_modules/` and scoped packages (`@scope/name`).
Packing:

* leaves out `node_modules` (nested packages are imported on their own) and links pointing outside the
  package folder;
* drops the `_resolved`, `_integrity`, ... fields older npm versions write into an installed
  `package.json`;
* never moves or deletes the folders, whatever *after import* says.

npm runs install scripts and may build native add-ons when the package is installed from the hub, as it
would from the original tarball. An installed folder can hold files built during installation (for example
`build/` of a native add-on); they are included as they are.

The command prints one line per item as it goes (`[12/120  10%] OK  path`). Files already in the repository
are skipped, so re-running an import is safe. Every import is logged
as a job (Admin → Import packages) and in the audit log.

## Missing dependencies

**Admin → Missing dependencies** shows what hosted packages need but the hub can't provide, so you know what to
fetch with `tools/hub-import`:

* **Missing packages**: dependencies of the hosted packages (latest version of each, or every version) that are
  *not hosted*, or hosted but with *no matching version* (npm ranges such as `^1.2.0 || >=3` and Python
  specifiers are checked). Optional dependencies / extras and npm peer dependencies can be included. Python
  dependencies that apply only under a condition (`python_version < "3.11"`, `sys_platform == "darwin"`) are
  marked and listed last. npm dependencies taken from git, files or URLs are left out. Export as CSV, or copy
  the ready-made `hub_import.py fetch ... --deps` commands.
* **Platform builds**: npm packages that ship native code as one optional package per platform (esbuild,
  rollup, sharp, swc, ...) with the Windows / Linux / macOS x64 and arm64 builds that are hosted or missing. npm
  silently skips a missing build, and the package then fails when it runs on that platform.
* **Requested but not hosted**: names pip or npm asked this hub for and didn't find (requests from package
  managers only). A name leaves the list once the package is imported.

## Languages

The site is available in **English** and **Russian**. An administrator chooses the language for the whole
site, for every visitor, at **Admin → Settings → Language**; users can't switch it. Error messages that pip,
npm and twine show follow the same setting.

Translations are ordinary gettext catalogs: `locale/ru/LC_MESSAGES/django.po` is the only file to edit. GNU
gettext is **not** needed (the hub reads, writes and compiles `.po` files itself), so this works on an offline
Windows server.

* `python manage.py makepo` collects every message from the templates, the Python code and the scripts
  (`t("...")` in `static/js`), adds new ones to the `.po` file untranslated, keeps existing translations and
  marks unused ones obsolete (`#~`).
* Edit `django.po` with any text editor or a `.po` editor such as Poedit. Keep placeholders such as `%(name)s`,
  `%%` and `{n}`, and HTML tags, as they are. Plural messages have three Russian forms (1, 2–4, 5+).
* `python manage.py makepo --check` fails while any message is untranslated (the test suite runs it too).
* The compiled `.mo` file is built automatically when the hub starts (`python manage.py compilepo` does it by
  hand); it is ignored by git.

The default FAQ questions and forum categories are shown translated until an administrator edits them; edited
text is shown exactly as written.

## Configuration

Settings come from a `.env` file in the project folder (copy `.env.example`; it is ignored by git) or
from environment variables, which win over the same line in `.env`. One `KEY=VALUE` per line; `#` starts a
comment and values may be quoted. Set `HUB_ENV_FILE` to read a different file.

| Variable | Default | Purpose |
|---|---|---|
| `HUB_SECRET_KEY` | dev key | **Set in production** |
| `HUB_DEBUG` | `true` | Set `false` in production |
| `HUB_ALLOWED_HOSTS` | `*` | Comma-separated host names |
| `HUB_CSRF_TRUSTED_ORIGINS` | – | e.g. `https://hub.example.com` |
| `HUB_PUBLIC_BASE_URL` | request host | Absolute base for npm tarball URLs behind a proxy |
| `HUB_TRUST_X_FORWARDED_FOR` | `false` | Use the client IP from the proxy header (needed for IP blocking behind nginx and similar) |
| `HUB_STORAGE_DIR` | `./media` | Where package files are stored |
| `HUB_IMPORT_DIR` | `./import` | Server folder for local imports (Admin → Import packages → Import from server folder) |
| `HUB_DB_NAME` / `HUB_DB_USER` | `pynodehub` | MySQL database and user |
| `HUB_DB_PASSWORD` | – | MySQL password |
| `HUB_DB_HOST` / `HUB_DB_PORT` | `127.0.0.1` / `3306` | MySQL server |
| `HUB_DB_CONN_MAX_AGE` | `60` | Seconds to keep database connections open |
| `HUB_TIME_ZONE` | `UTC` | Display time zone. Any zone works; MySQL's time-zone tables are not needed |
| `HUB_NPM_MAX_PUBLISH_MB` | 300 | Max `npm publish` body |
| `HUB_UPLOAD_MAX_FILES` / `HUB_UPLOAD_MAX_FIELDS` | `1000` / `10000` | Files / form fields per request. Admin → Import packages uploads in batches of 50 files, so these only matter without JavaScript |
| `HUB_IMPORT_BACKGROUND` | `true` | Run server-folder imports in a background thread with live progress (`false`: run them inside the request) |

Runtime settings (site language, authentication requirement, registration, download switches, monitoring
thresholds, auto-block, upload size) are edited at **Admin → Settings**.

### Production notes
* Run behind a reverse proxy (nginx, IIS) with a WSGI server (`gunicorn hub.wsgi` / `waitress-serve hub.wsgi:application`).
* `python manage.py collectstatic` and serve `staticfiles/` at `/static/`. Do **not** serve the storage
  directory directly: downloads must go through the app so access rules and the audit log apply.
* Back up the MySQL database **and** the storage directory together: the database holds metadata, the
  storage directory holds the package files. Schedule `python manage.py prune_audit --days 365 --downloads-days 90`
  to keep the audit table bounded.
* The default cache is per-process. With several workers, an IP block or settings change can take up to
  ~30 seconds to reach every worker. Configure a shared cache (Redis or Memcached) in
  `hub/settings.py` for instant propagation.

## Project layout

```
hub/        settings, root URLs
core/       site settings (incl. authentication mode), IP blocks, traffic alerts, middleware, home/docs, JSON API
accounts/   custom User (suspension, download block), auth views, profiles
tokens/     API keys + request authentication (Bearer / Basic __token__)
registry/   repositories, packages, versions, files, dependencies; pip/twine + npm protocol views,
            web UI, publishing/download services, file importer
audit/      audit events + login signal handlers
forum/      categories, topics, posts
console/    admin console (/manage/)
tools/hub-import/   standalone import CLI
locale/     translations (locale/ru/LC_MESSAGES/django.po)
```
