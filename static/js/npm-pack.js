/* Pack installed npm packages (a node_modules folder chosen in the browser) into npm tarballs.
 *
 * Mirrors registry/npmdir.py on the server, so a folder uploaded from the browser and the same folder imported
 * from the server's import folder give the same packages:
 *  - a folder with a package.json that has a name and a version and is not "private" is a package; the folder
 *    that was chosen is not itself one;
 *  - below a package only its node_modules folder holds further packages, so a package.json in a test fixture
 *    is part of its package, not a package of its own;
 *  - dot folders are not searched for packages, except node_modules/.pnpm;
 *  - each package is packed like `npm pack`: files under package/, sorted, fixed time and mode, no node_modules;
 *    npm's install-time "_resolved", "_integrity", ... fields are removed from package.json;
 *  - the same name@version found twice (pnpm links) is packed once.
 *
 * Works in browsers and in Node 18+ (Blob, File, CompressionStream, Response, TextEncoder).
 */
(function (root) {
  "use strict";

  const NODE_MODULES = "node_modules";
  const TAR_MTIME = 499162500; // 1985-10-26 08:15:00 UTC, as npm pack writes
  const enc = new TextEncoder();

  function dirname(path) { const i = path.lastIndexOf("/"); return i < 0 ? "" : path.slice(0, i); }

  // entries: [{path: "node_modules/chalk/package.json", file: File|Blob}], paths relative to (and starting
  // with) the chosen folder's name, as File.webkitRelativePath gives them.
  async function findPackages(entries) {
    const byDir = new Map();
    for (const e of entries) {
      const path = e.path.replace(/\\/g, "/");
      if (path.endsWith("/package.json") || path === "package.json") byDir.set(dirname(path), e.file);
    }
    const top = entries.length ? entries[0].path.replace(/\\/g, "/").split("/")[0] : "";
    const dirs = Array.from(byDir.keys()).sort(function (a, b) { return a.length - b.length || (a < b ? -1 : 1); });
    const packages = new Map();   // dir -> {dir, manifest, raw}
    const projects = new Set();   // dirs with a package.json that are not importable (still a boundary)
    const skipped = [];
    for (const dir of dirs) {
      if (dir === "" || dir === top) continue;   // the chosen folder itself: searched, never a package
      // the nearest folder above with a package.json (package or project): below it, only node_modules counts
      let owner = null;
      for (let d = dirname(dir); d; d = dirname(d)) {
        if (packages.has(d) || projects.has(d)) { owner = d; break; }
      }
      const rest = owner === null ? dir.slice(top.length + 1) : dir.slice(owner.length + 1);
      if (owner !== null && rest.split("/")[0] !== NODE_MODULES) continue;          // fixture inside a package
      const parts = rest.split("/");
      const above = owner === null ? top : owner.split("/").pop();   // the folder just above parts[0]
      const hidden = parts.some(function (seg, i) {
        return seg.startsWith(".") && !(seg === ".pnpm" && (i === 0 ? above : parts[i - 1]) === NODE_MODULES);
      });
      if (hidden) continue;
      let manifest;
      const raw = await byDir.get(dir).text();
      try { manifest = JSON.parse(raw.replace(/^\uFEFF/, "")); } catch (err) {
        projects.add(dir); skipped.push({ dir: dir, reason: "package.json is not valid JSON" }); continue;
      }
      if (!importable(manifest)) { projects.add(dir); continue; }
      packages.set(dir, { dir: dir, manifest: manifest, raw: raw, files: [] });
    }
    // give every file to its package: the deepest package folder above it, not crossing a node_modules folder
    const dirsDeepFirst = Array.from(packages.keys()).sort(function (a, b) { return b.length - a.length; });
    for (const e of entries) {
      const path = e.path.replace(/\\/g, "/");
      for (const dir of dirsDeepFirst) {
        if (path.startsWith(dir + "/")) {
          const rel = path.slice(dir.length + 1);
          if (rel.split("/").indexOf(NODE_MODULES) < 0) packages.get(dir).files.push({ rel: rel, file: e.file });
          break;
        }
      }
    }
    const seen = new Set();
    const out = [];
    for (const pkg of packages.values()) {
      const key = pkg.manifest.name + "@" + pkg.manifest.version;
      if (seen.has(key)) continue;
      seen.add(key);
      pkg.files.sort(function (a, b) { return a.rel < b.rel ? -1 : a.rel > b.rel ? 1 : 0; });
      out.push(pkg);
    }
    out.sort(function (a, b) { return a.dir < b.dir ? -1 : 1; });
    return { packages: out, skipped: skipped };
  }

  function importable(m) {
    return !!m && typeof m === "object" && typeof m.name === "string" && m.name !== "" &&
      typeof m.version === "string" && m.version !== "" && m.private !== true;
  }

  function cleanManifest(raw) {
    const data = JSON.parse(raw.replace(/^\uFEFF/, ""));
    const keys = Object.keys(data);
    if (!keys.some(function (k) { return k.charAt(0) === "_"; })) return enc.encode(raw);
    const cleaned = {};
    keys.forEach(function (k) { if (k.charAt(0) !== "_") cleaned[k] = data[k]; });
    return enc.encode(JSON.stringify(cleaned, null, 2) + "\n");
  }

  // ---- tar (ustar headers, a PAX header for names that don't fit)
  function octal(n, width) { return n.toString(8).padStart(width - 1, "0") + "\0"; }

  function header(name, size, type) {
    const h = new Uint8Array(512);
    const put = function (str, off, len) { const b = enc.encode(str); h.set(b.subarray(0, len), off); };
    put(name, 0, 100);
    put(octal(0o644, 8), 100, 8);
    put(octal(0, 8), 108, 8);
    put(octal(0, 8), 116, 8);
    put(octal(size, 12), 124, 12);
    put(octal(TAR_MTIME, 12), 136, 12);
    put("        ", 148, 8);
    put(type, 156, 1);
    put("ustar\0" + "00", 257, 8);
    let sum = 0;
    for (let i = 0; i < 512; i++) sum += h[i];
    put(sum.toString(8).padStart(6, "0") + "\0 ", 148, 8);
    return h;
  }

  function pad(size) { const r = size % 512; return r ? new Uint8Array(512 - r) : null; }

  function paxRecord(key, value) {
    const body = " " + key + "=" + value + "\n";
    let len = enc.encode(body).length + 1;
    while (String(len).length + enc.encode(body).length !== len) len = String(len).length + enc.encode(body).length;
    return enc.encode(len + body);
  }

  function entryParts(name, data, size) {
    const parts = [];
    const nameBytes = enc.encode(name);
    if (nameBytes.length > 100 || /[^\x20-\x7e]/.test(name)) {
      const rec = paxRecord("path", name);
      parts.push(header("PaxHeader/" + name.slice(-80).replace(/[^\x20-\x7e]/g, "_"), rec.length, "x"), rec);
      const p = pad(rec.length); if (p) parts.push(p);
      name = name.slice(-100).replace(/[^\x20-\x7e]/g, "_");
    }
    parts.push(header(name, size, "0"), data);
    const p = pad(size); if (p) parts.push(p);
    return parts;
  }

  // Pack one package (from findPackages) into a gzipped tarball File named <name>-<version>.tgz.
  async function pack(pkg) {
    const parts = [];
    for (const f of pkg.files) {
      if (f.rel === "package.json") {
        const data = cleanManifest(pkg.raw);
        parts.push.apply(parts, entryParts("package/package.json", data, data.length));
      } else {
        parts.push.apply(parts, entryParts("package/" + f.rel, f.file, f.file.size));
      }
    }
    parts.push(new Uint8Array(1024)); // end of archive
    const tar = new Blob(parts);
    const gz = await new Response(tar.stream().pipeThrough(new CompressionStream("gzip"))).blob();
    const m = pkg.manifest;
    const filename = m.name.replace(/^@/, "").replace("/", "-") + "-" + m.version + ".tgz";
    return new File([gz], filename, { type: "application/gzip" });
  }

  const api = { findPackages: findPackages, pack: pack, importable: importable };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.HubNpmPack = api;
})(typeof window !== "undefined" ? window : globalThis);
