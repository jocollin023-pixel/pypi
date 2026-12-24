# hub-import

Standalone command-line tool for moving packages into a Python & Node Hub. It runs **outside** the hub
(any machine with Python 3.8+), needs no third-party packages, and talks to the hub only through its
public registry API with an API key.

Typical uses:

* **Seeding** a fresh hub with the packages your teams depend on.
* **Air-gapped networks**: `fetch` on a machine with internet access, carry the `bundle/` folder across,
  `push` inside the closed network.
* **Bulk uploads** of folders full of wheels / sdists / npm tarballs.

## Commands

```bash
# Check URL + API key (lists the repositories you can see)
python hub_import.py check --hub https://hub.example.com --api-key phub_xxx

# Download from upstream into ./bundle
python hub_import.py fetch pypi requests "flask==3.0.0" -o bundle
python hub_import.py fetch pypi -r requirements.txt --deps -o bundle          # full dependency tree (pip download)
python hub_import.py fetch pypi numpy --deps \
    --pip-args "--platform manylinux2014_x86_64 --python-version 3.12 --only-binary=:all:" -o bundle
python hub_import.py fetch pypi django --all-versions 5 --no-sdist -o bundle   # newest 5 releases
python hub_import.py fetch npm express react@18.2.0 "@types/node@^20" --deps -o bundle

# Upload a folder. Python files (.whl, .tar.gz, .zip, .tar.bz2, .tar.xz) go to the Python repo, npm
# tarballs (.tgz, .tar.gz) to the npm repo; .tar.gz/.tgz are opened to tell them apart. Files already on
# the hub are skipped.
python hub_import.py push bundle --hub https://hub.example.com --api-key phub_xxx --pypi-repo pypi --npm-repo npm

# Fetch + push in one go
python hub_import.py mirror npm lodash --deps --hub https://hub.example.com --api-key phub_xxx
```

`HUB_URL` and `HUB_API_KEY` (or `HUB_TOKEN`) environment variables can replace `--hub` / `--api-key`.
`HUB_PYPI_UPSTREAM` / `HUB_NPM_UPSTREAM` point `fetch` at a different upstream (e.g. an internal mirror).

## Notes

* The API key needs the **publish** scope. New package names become owned by the key's user; adding
  versions to existing packages requires being a maintainer (administrators can do both).
* `fetch npm --deps` resolves semver ranges itself (`^`, `~`, `x`, `>=`, `||`, hyphen ranges, dist-tags,
  `npm:` aliases); add `--dev` for devDependencies, `--no-peer` to skip peerDependencies.
* `fetch pypi --deps` delegates resolution to `pip download`, so target platform / Python version can be
  chosen with `--pip-args`.
* Downloads are verified against upstream sha256 (PyPI) / sha1 (npm) digests; the hub verifies again on upload.
* A `manifest.json` listing fetched files is written into the bundle folder.
