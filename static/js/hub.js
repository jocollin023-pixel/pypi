// Translations: base.html puts the site language's strings in <script id="hub-i18n">. t("Uploading {n}…", {n: 3})
const HUB_I18N = (function () {
  const node = document.getElementById("hub-i18n");
  try { return (node && JSON.parse(node.textContent)) || {}; } catch (err) { return {}; }
})();
const HUB_LANG = document.documentElement.lang || "en";
function t(msg, params) {
  const text = HUB_I18N[msg] || msg;
  if (!params) return text;
  return text.replace(/\{(\w+)\}/g, function (m, k) { return Object.prototype.hasOwnProperty.call(params, k) ? params[k] : m; });
}

// Confirm a button's action: <button data-confirm-click="Delete these?">
document.addEventListener("click", function (e) {
  const btn = e.target.closest && e.target.closest("[data-confirm-click]");
  if (btn && !window.confirm(btn.getAttribute("data-confirm-click"))) e.preventDefault();
});

// Submit a form when the control changes: <select data-autosubmit>
document.addEventListener("change", function (e) {
  if (e.target.hasAttribute && e.target.hasAttribute("data-autosubmit") && e.target.form) e.target.form.submit();
});

// Copy-to-clipboard buttons: <button data-copy="#target"> or data-copy-text="...">
document.addEventListener("click", function (e) {
  const btn = e.target.closest("[data-copy], [data-copy-text]");
  if (!btn) return;
  e.preventDefault();
  let text = btn.getAttribute("data-copy-text");
  if (text === null) {
    const el = document.querySelector(btn.getAttribute("data-copy"));
    text = el ? el.innerText.trim() : "";
  }
  navigator.clipboard.writeText(text).then(function () {
    const old = btn.textContent;
    btn.textContent = t("Copied");
    setTimeout(function () { btn.textContent = old; }, 1400);
  });
});

// Confirm dangerous actions: <form data-confirm="Are you sure?">
document.addEventListener("submit", function (e) {
  const form = e.target;
  const msg = form.getAttribute("data-confirm");
  if (msg && !window.confirm(msg)) e.preventDefault();
});

// Select-all checkbox: <input type=checkbox data-select-all="name">
document.addEventListener("change", function (e) {
  const name = e.target.getAttribute && e.target.getAttribute("data-select-all");
  if (!name) return;
  document.querySelectorAll('input[type=checkbox][name="' + name + '"]').forEach(function (cb) {
    cb.checked = e.target.checked;
  });
});

// Live traffic widget on the console traffic page.
(function () {
  const box = document.getElementById("live-traffic");
  if (!box) return;
  const url = box.getAttribute("data-url");
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"})[c]; }); }
  function refresh() {
    fetch(url, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) {
      document.getElementById("live-minute").textContent = d.last_minute;
      document.getElementById("live-hour").textContent = d.last_hour;
      document.getElementById("live-alerts").textContent = d.open_alerts;
      const body = document.getElementById("live-rows");
      if (!d.rows.length) { body.innerHTML = '<tr><td colspan="5" class="empty">' + t("No downloads in the last hour.") + "</td></tr>"; return; }
      body.innerHTML = d.rows.map(function (r) {
        return '<tr class="' + (r.blocked ? "blocked" : (r.hot ? "hot" : "")) + '"><td class="mono">' + esc(r.ip) +
          '</td><td class="num">' + r.downloads + '</td><td class="num">' + r.window + '</td><td class="num">' + r.packages +
          '</td><td>' + (r.blocked ? '<span class="badge danger">' + t("blocked") + "</span>" : (r.hot ? '<span class="badge warn">' + t("hot") + "</span>" : "")) + "</td></tr>";
      }).join("");
      document.getElementById("live-time").textContent = new Date(d.time).toLocaleTimeString(HUB_LANG);
    }).catch(function () {});
  }
  refresh();
  setInterval(refresh, 5000);
})();

// Markdown editor: Write / Preview tabs for <textarea data-markdown>
document.querySelectorAll("textarea[data-markdown]").forEach(function (area) {
  const form = area.closest("form");
  const tabs = document.createElement("div");
  tabs.className = "md-tabs";
  tabs.innerHTML = '<button type="button" class="active" data-tab="write">' + t("Write") + "</button>" +
                   '<button type="button" data-tab="preview">' + t("Preview") + "</button>";
  const preview = document.createElement("div");
  preview.className = "md-preview markdown";
  preview.hidden = true;
  area.parentNode.insertBefore(tabs, area);
  area.parentNode.insertBefore(preview, area.nextSibling);
  tabs.addEventListener("click", function (e) {
    const btn = e.target.closest("button[data-tab]");
    if (!btn) return;
    tabs.querySelectorAll("button").forEach(function (b) { b.classList.toggle("active", b === btn); });
    const showPreview = btn.getAttribute("data-tab") === "preview";
    area.hidden = showPreview;
    preview.hidden = !showPreview;
    if (!showPreview) return;
    preview.innerHTML = '<span class="muted">' + t("Loading preview…") + "</span>";
    const body = new FormData();
    body.append("body", area.value);
    const csrf = form && form.querySelector("input[name=csrfmiddlewaretoken]");
    fetch("/forum/preview/", {method: "POST", body: body, credentials: "same-origin",
                              headers: {"X-CSRFToken": csrf ? csrf.value : ""}})
      .then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) { preview.innerHTML = html || '<span class="muted">' + t("Nothing to preview.") + "</span>"; })
      .catch(function () { preview.innerHTML = '<span class="muted">' + t("Preview unavailable.") + "</span>"; });
  });
});

// Home page: "Packages over time" line chart (cumulative packages per ecosystem), drawn as SVG.
(function () {
  const SVG = "http://www.w3.org/2000/svg";
  const SERIES = [{ key: "python", name: "Python" }, { key: "node", name: "Node" }];

  function el(name, attrs, parent) {
    const n = document.createElementNS(SVG, name);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function parseDate(s) { const p = s.split("-"); return new Date(+p[0], +p[1] - 1, +p[2]); }
  function fmtDate(d, withYear) {
    return d.toLocaleDateString(HUB_LANG, withYear ? { month: "short", day: "numeric", year: "numeric" } : { month: "short", day: "numeric" });
  }
  function fmtMonth(d) { return d.toLocaleDateString(HUB_LANG, { month: "short", year: "numeric" }); }
  function niceStep(max, count) {
    const raw = Math.max(max, 1) / count, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const n = raw / mag, step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * mag;
    return Math.max(1, Math.round(step));
  }

  function draw(box, data) {
    box.innerHTML = "";
    const pts = data.points, W = box.clientWidth, H = box.clientHeight;
    if (!W || !pts.length) return;
    const dates = pts.map(function (p) { return parseDate(p.date); });
    const m = { top: 10, right: 92, bottom: 26, left: 38 };
    const iw = W - m.left - m.right, ih = H - m.top - m.bottom;
    const t0 = dates[0].getTime(), t1 = Math.max(dates[dates.length - 1].getTime(), t0 + 864e5);
    const maxV = Math.max.apply(null, pts.map(function (p) { return Math.max(p.python, p.node); }));
    const step = niceStep(maxV, 4), yMax = Math.max(step, Math.ceil(maxV / step) * step);
    const x = function (d) { return m.left + (d.getTime() - t0) / (t1 - t0) * iw; };
    const y = function (v) { return m.top + ih - v / yMax * ih; };
    const multiYear = dates[0].getFullYear() !== dates[dates.length - 1].getFullYear();

    const svg = el("svg", { viewBox: "0 0 " + W + " " + H, "aria-hidden": "true" }, box);
    // recessive grid + y ticks
    for (let v = 0; v <= yMax; v += step) {
      el("line", { class: v ? "grid-line" : "axis-line", x1: m.left, x2: m.left + iw, y1: y(v), y2: y(v) }, svg);
      el("text", { class: "tick", x: m.left - 8, y: y(v) + 4, "text-anchor": "end" }, svg).textContent = v.toLocaleString(HUB_LANG);
    }
    // x ticks: up to ~6, evenly spaced over the points
    const nx = Math.max(2, Math.min(6, Math.floor(iw / 90)));
    const seen = {};
    for (let i = 0; i < nx; i++) {
      const idx = Math.round(i * (pts.length - 1) / (nx - 1)), d = dates[idx];
      if (seen[idx]) continue; seen[idx] = 1;
      const anchor = i === 0 ? "start" : i === nx - 1 ? "end" : "middle";
      el("text", { class: "tick", x: x(d), y: m.top + ih + 18, "text-anchor": anchor }, svg).textContent =
        multiYear ? fmtMonth(d) : fmtDate(d, false);
    }
    // lines
    SERIES.forEach(function (s) {
      // a running total changes in steps: flat until the date a package arrives, then up
      const dpath = pts.map(function (p, i) {
        const px = x(dates[i]).toFixed(1), py = y(p[s.key]).toFixed(1);
        return i ? "H" + px + "V" + py : "M" + px + "," + py;
      }).join("");
      el("path", { class: "series " + s.key, d: dpath }, svg);
    });
    // direct labels at the line ends, nudged apart when they would overlap
    const last = pts[pts.length - 1], ex = x(dates[dates.length - 1]);
    const labels = SERIES.map(function (s) { return { s: s, y: y(last[s.key]), ly: y(last[s.key]) }; })
      .sort(function (a, b) { return a.y - b.y; });
    if (labels.length === 2 && labels[1].ly - labels[0].ly < 15) {
      const mid = (labels[0].ly + labels[1].ly) / 2;
      labels[0].ly = mid - 7.5; labels[1].ly = mid + 7.5;
    }
    labels.forEach(function (l) {
      el("circle", { class: "end-dot " + l.s.key, cx: ex, cy: l.y, r: 3.5 }, svg);
      el("text", { class: "end-label", x: ex + 8, y: l.ly + 4 }, svg).textContent =
        l.s.name + " " + last[l.s.key].toLocaleString(HUB_LANG);
    });

    // hover layer: crosshair, dots and a tooltip at the nearest point
    const hover = el("g", { style: "display:none" }, svg);
    const cross = el("line", { class: "crosshair", y1: m.top, y2: m.top + ih }, hover);
    const dots = SERIES.map(function (s) { return el("circle", { class: "dot " + s.key, r: 4.5 }, hover); });
    const tip = document.createElement("div");
    tip.className = "chart-tip"; tip.style.display = "none"; box.appendChild(tip);
    const hit = el("rect", { x: m.left - 6, y: 0, width: iw + 12, height: H, fill: "transparent" }, svg);
    function show(evt) {
      const r = svg.getBoundingClientRect(), mx = (evt.clientX - r.left) * (W / r.width);
      const t = t0 + (Math.min(Math.max(mx, m.left), m.left + iw) - m.left) / iw * (t1 - t0);
      let best = 0;
      for (let i = 1; i < dates.length; i++) if (Math.abs(dates[i] - t) < Math.abs(dates[best] - t)) best = i;
      const p = pts[best], px = x(dates[best]);
      hover.style.display = "";
      cross.setAttribute("x1", px); cross.setAttribute("x2", px);
      SERIES.forEach(function (s, i) { dots[i].setAttribute("cx", px); dots[i].setAttribute("cy", y(p[s.key])); });
      const label = data.step === "day" ? fmtDate(dates[best], true) : t("Up to {date}", { date: fmtDate(dates[best], true) });
      tip.innerHTML = '<div class="d"></div>' + SERIES.map(function (s) {
        return '<div class="r"><i class="sw ' + (s.key === "python" ? "py" : "node") + '"></i>' + s.name + "<b>" + p[s.key].toLocaleString(HUB_LANG) + "</b></div>";
      }).join("") + '<div class="r tot">' + t("Total") + "<b>" + (p.python + p.node).toLocaleString(HUB_LANG) + "</b></div>";
      tip.firstChild.textContent = label;
      tip.style.display = "";
      const tw = tip.offsetWidth, left = px + 12 + tw > W ? px - 12 - tw : px + 12;
      tip.style.left = Math.max(0, left) + "px"; tip.style.top = m.top + "px";
    }
    function hide() { hover.style.display = "none"; tip.style.display = "none"; }
    hit.addEventListener("pointermove", show);
    hit.addEventListener("pointerdown", show);
    hit.addEventListener("pointerleave", hide);
  }

  document.querySelectorAll("[data-growth-chart]").forEach(function (box) {
    const src = document.getElementById(box.getAttribute("data-growth-chart"));
    if (!src) return;
    const data = JSON.parse(src.textContent);
    draw(box, data);
    if (window.ResizeObserver) {
      let w = box.clientWidth;
      new ResizeObserver(function () { if (box.clientWidth !== w) { w = box.clientWidth; draw(box, data); } }).observe(box);
    }
  });
})();

// FAQ: filter questions as you type, and open the question named in the URL (#faq-12).
(function () {
  const input = document.getElementById("faq-search");
  if (!input) return;
  const items = Array.prototype.slice.call(document.querySelectorAll("[data-faq-item]"));
  const sections = document.querySelectorAll("[data-faq-section]");
  const none = document.getElementById("faq-none");
  input.addEventListener("input", function () {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = 0;
    items.forEach(function (item) {
      const text = item.textContent.toLowerCase();
      const match = words.every(function (w) { return text.indexOf(w) !== -1; });
      item.hidden = !match;
      item.open = match && words.length > 0;
      if (match) shown++;
    });
    sections.forEach(function (s) { s.hidden = !s.querySelector("[data-faq-item]:not([hidden])"); });
    none.hidden = shown > 0;
  });
  if (location.hash.indexOf("#faq-") === 0) {
    const target = document.getElementById(location.hash.slice(1));
    if (target) { target.open = true; target.scrollIntoView(); }
  }
})();

// Import jobs: live progress while a job runs (job page and the import folder page's recent jobs list).
(function () {
  const BADGE = { done: "ok", failed: "danger", partial: "warn", running: "info" };
  document.querySelectorAll("[data-import-job]").forEach(function (el) {
    if (el.dataset.running !== "1") return;
    const url = el.dataset.importJob;
    const all = function (f) { return el.querySelectorAll('[data-f="' + f + '"]'); };
    const set = function (f, v) { all(f).forEach(function (n) { n.textContent = v; }); };
    const fmt = function (n) { return Number(n).toLocaleString(HUB_LANG); };
    function render(d) {
      ["imported", "skipped", "failed"].forEach(function (k) { set(k, fmt(d[k])); });
      set("count", fmt(d.done) + (d.total ? " / " + fmt(d.total) : ""));
      all("bar").forEach(function (b) {
        b.style.width = d.percent + "%";
        const meter = b.parentElement;
        if (meter.getAttribute("role") === "progressbar") meter.setAttribute("aria-valuenow", d.percent);
      });
      all("status").forEach(function (b) {
        b.textContent = d.stalled ? t("stalled") : (d.status_label || d.status);
        b.className = "badge " + (d.stalled ? "danger" : (BADGE[d.status] || ""));
      });
      if (d.stalled) {
        set("headline", t("No progress for 10 minutes"));
        set("current", t("The server may have been restarted during the import. Files that were not reached can be imported again."));
      } else if (d.running) {
        set("headline", t("Importing… {percent}%", { percent: d.percent }));
        set("current", d.current ? t("Working on {name}", { name: d.current }) : t("Starting…"));
      } else {
        set("headline", t("Finished: {imported} imported, {skipped} skipped, {failed} failed",
                           { imported: fmt(d.imported), skipped: fmt(d.skipped), failed: fmt(d.failed) }));
        set("current", "");
      }
      const box = el.querySelector(".import-progress");
      if (box) {
        box.classList.toggle("finished", !d.running);
        box.classList.toggle("has-failures", !d.running && d.failed > 0);
      }
      all("log").forEach(function (log) {
        const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 24;
        log.textContent = (d.log_truncated ? t("… (earlier lines hidden until the job finishes)") + "\n" : "") + (d.log || t("(empty)"));
        if (atEnd) log.scrollTop = log.scrollHeight;
      });
      if (!d.running) {
        el.querySelectorAll(".small-meter").forEach(function (m) { m.remove(); });
        if (el.tagName === "TR") all("count").forEach(function (n) { n.remove(); });
      }
    }
    function tick() {
      fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (d) {
          render(d);
          if (!d.running) {
            // the full log (not only its tail) once the job is done
            if (d.log_truncated && el.querySelector('[data-f="log"]')) location.reload();
            return;
          }
          setTimeout(tick, d.stalled ? 30000 : 1000);
        })
        .catch(function () { setTimeout(tick, 5000); });
    }
    all("log").forEach(function (log) { log.scrollTop = log.scrollHeight; });   // newest lines first in view
    tick();
  });
})();

// Import folder: send the ticked items as one newline-separated field instead of one field per checkbox,
// so a selection of thousands stays within the server's limit on form fields.
document.querySelectorAll("form[data-pack-selection]").forEach(function (form) {
  const name = form.dataset.packSelection;
  form.addEventListener("submit", function (e) {
    if (e.submitter && e.submitter.name === "all") return;   // "Import all" needs no list
    const boxes = form.querySelectorAll('input[type=checkbox][name="' + name + '"]');
    const list = document.createElement("textarea");
    list.name = name + "_list";
    list.hidden = true;
    list.value = Array.prototype.filter.call(boxes, function (b) { return b.checked; })
      .map(function (b) { return b.value; }).join("\n");
    form.appendChild(list);
    boxes.forEach(function (b) { b.disabled = true; });
  });
  // coming back with the browser's Back button: make the checkboxes usable again
  window.addEventListener("pageshow", function () {
    form.querySelectorAll('input[type=checkbox][name="' + name + '"]').forEach(function (b) { b.disabled = false; });
    form.querySelectorAll('textarea[name="' + name + '_list"]').forEach(function (t) { t.remove(); });
  });
});

// Admin upload: many files are sent in batches (one request per batch, all adding to one import job), with a
// progress bar. One huge request would hit the server's limits on files per request and could time out.
document.querySelectorAll("form[data-batch-upload]").forEach(function (form) {
  const MAX_FILES = 50;
  const MAX_BYTES = 200 * 1024 * 1024;
  const box = form.querySelector(".upload-progress");
  const ui = function (k) { return form.querySelector('[data-u="' + k + '"]'); };
  const fmt = function (n) { return Number(n).toLocaleString(HUB_LANG); };
  function batches(files) {
    const out = [];
    let cur = [], size = 0;
    files.forEach(function (f) {
      if (cur.length && (cur.length >= MAX_FILES || size + f.size > MAX_BYTES)) { out.push(cur); cur = []; size = 0; }
      cur.push(f); size += f.size;
    });
    if (cur.length) out.push(cur);
    return out;
  }
  function send(batch, extra, onProgress) {
    return new Promise(function (resolve, reject) {
      const data = new FormData();
      form.querySelectorAll("input:not([type=file]), select, textarea").forEach(function (el) {
        if (el.name && !el.disabled) data.append(el.name, el.value);
      });
      Object.keys(extra).forEach(function (k) { data.append(k, extra[k]); });
      batch.forEach(function (f) { data.append("files", f, f.name); });
      const xhr = new XMLHttpRequest();
      xhr.open("POST", form.action || location.href);
      xhr.setRequestHeader("X-Upload-Batch", "1");
      xhr.upload.onprogress = function (e) { if (e.lengthComputable) onProgress(e.loaded / e.total); };
      xhr.onload = function () {
        let body = null;
        try { body = JSON.parse(xhr.responseText); } catch (err) { /* not JSON */ }
        if (xhr.status === 200 && body) resolve(body);
        else reject(new Error((body && body.error) || t("The server answered {status} {text}", { status: xhr.status, text: xhr.statusText })));
      };
      xhr.onerror = function () { reject(new Error(t("The connection to the server was lost."))); };
      xhr.send(data);
    });
  }
  const folderInput = form.querySelector("input[data-npm-folder]");
  // npm-pack.js is loaded after this file, so check once every script has run
  document.addEventListener("DOMContentLoaded", function () {
    if (folderInput && window.HubNpmPack && window.CompressionStream) folderInput.closest(".folder-pick").hidden = false;
  });
  function fail(message) {
    box.hidden = false;
    box.classList.add("failed");
    ui("headline").textContent = t("Upload stopped");
    ui("detail").textContent = message;
  }
  // installed npm packages from the chosen folder -> tarball Files
  async function packFolder(fileList) {
    const entries = Array.prototype.map.call(fileList, function (f) {
      return { path: f.webkitRelativePath || f.name, file: f };
    });
    ui("headline").textContent = t("Finding packages in {n} files…", { n: fmt(entries.length) });
    const found = await window.HubNpmPack.findPackages(entries);
    const out = [];
    for (let i = 0; i < found.packages.length; i++) {
      const pkg = found.packages[i];
      ui("headline").textContent = t("Packing {n} packages…", { n: fmt(found.packages.length) });
      ui("count").textContent = t("{done} / {total} packed", { done: fmt(i), total: fmt(found.packages.length) });
      ui("detail").textContent = pkg.manifest.name + " " + pkg.manifest.version;
      ui("bar").style.width = Math.floor((i / found.packages.length) * 100) + "%";
      out.push(await window.HubNpmPack.pack(pkg));
    }
    return { files: out, skipped: found.skipped };
  }
  form.addEventListener("submit", async function (e) {
    const input = form.querySelector('input[type=file][name="files"]');
    let files = Array.prototype.slice.call(input.files || []);
    const folder = folderInput && !folderInput.closest(".folder-pick").hidden ? folderInput.files : null;
    if (!(folder && folder.length) && (!files.length || !window.FormData || !window.XMLHttpRequest)) return;   // plain form post
    e.preventDefault();
    box.classList.remove("failed");
    if (folder && folder.length) {
      const repo = form.querySelector("select");
      if (repo && repo.selectedIndex >= 0 && /\(Python\)\s*$/.test(repo.options[repo.selectedIndex].text)) {
        fail(t("Installed npm packages go to an npm repository: choose one above."));
        return;
      }
      box.hidden = false;
      form.querySelector("button").disabled = true;
      let packed;
      try { packed = await packFolder(folder); } catch (err) {
        form.querySelector("button").disabled = false;
        fail(t("Could not pack the folder: {error}", { error: err.message }));
        return;
      }
      form.querySelector("button").disabled = false;
      if (!packed.files.length) {
        fail(t("No installed npm packages found in that folder (a package is a folder with a package.json that has " +
               "a name and a version and is not private). Choose a node_modules folder."));
        return;
      }
      files = files.concat(packed.files);
    }
    const parts = batches(files);
    const totalBytes = files.reduce(function (s, f) { return s + f.size; }, 0) || 1;
    const button = form.querySelector("button");
    button.disabled = true;
    box.hidden = false;
    let sentBytes = 0, done = 0, job = null;
    ui("headline").textContent = t("Uploading files: {n}…", { n: fmt(files.length) });
    function show(fraction, current) {
      const pct = Math.min(99, Math.floor(((sentBytes + fraction * current) / totalBytes) * 100));
      ui("bar").style.width = pct + "%";
      ui("bar").parentElement.setAttribute("aria-valuenow", pct);
    }
    (function next(i) {
      if (i >= parts.length) {
        ui("bar").style.width = "100%";
        ui("headline").textContent = t("Done");
        location.href = job.url;
        return;
      }
      const batch = parts[i];
      const bytes = batch.reduce(function (s, f) { return s + f.size; }, 0);
      ui("count").textContent = t("{done} / {total} files", { done: fmt(done), total: fmt(files.length) });
      ui("detail").textContent = batch.length > 1
        ? t("Batch {n} of {total}: {name} and {more} more", { n: i + 1, total: parts.length, name: batch[0].name, more: batch.length - 1 })
        : t("Batch {n} of {total}: {name}", { n: i + 1, total: parts.length, name: batch[0].name });
      const extra = { total: files.length };
      if (job) extra.job = job.job;
      if (i === parts.length - 1) extra.last = "1";
      send(batch, extra, function (f) { show(f, bytes); }).then(function (body) {
        job = body;
        sentBytes += bytes;
        done += batch.length;
        show(0, 0);
        ui("count").textContent = t("{done} / {total} files", { done: fmt(done), total: fmt(files.length) });
        ui("detail").textContent = t("{imported} imported, {skipped} skipped, {failed} failed so far",
                                     { imported: fmt(body.imported), skipped: fmt(body.skipped), failed: fmt(body.failed) });
        next(i + 1);
      }).catch(function (err) {
        ui("headline").textContent = t("Upload stopped");
        ui("detail").textContent = err.message + (job ? " " + t("Files sent so far are in import job #{job}.", { job: job.job }) : "");
        box.classList.add("failed");
        button.disabled = false;
      });
    })(0);
  });
});

// Upload page: several files, sent one per request with a row per file showing progress and the result.
document.querySelectorAll("form[data-file-upload]").forEach(function (form) {
  const box = document.querySelector(".upload-results");
  if (!box || !window.FormData || !window.XMLHttpRequest) return;
  const r = function (k) { return box.querySelector('[data-r="' + k + '"]'); };
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]; }); }
  function sendOne(file, onProgress) {
    return new Promise(function (resolve) {
      const data = new FormData();
      form.querySelectorAll("input:not([type=file]), select").forEach(function (el) { if (el.name) data.append(el.name, el.value); });
      data.append("file", file, file.name);
      const xhr = new XMLHttpRequest();
      xhr.open("POST", form.action || location.href);
      xhr.setRequestHeader("X-Upload-Batch", "1");
      xhr.upload.onprogress = function (e) { if (e.lengthComputable) onProgress(e.loaded / e.total); };
      xhr.onload = function () {
        let body = null;
        try { body = JSON.parse(xhr.responseText); } catch (err) { /* not JSON */ }
        if (body && body.results && body.results.length) resolve(body.results[0]);
        else resolve({ ok: false, message: (body && body.error) || t("The server answered {status} {text}", { status: xhr.status, text: xhr.statusText }) });
      };
      xhr.onerror = function () { resolve({ ok: false, message: t("The connection to the server was lost.") }); };
      xhr.send(data);
    });
  }
  const input = form.querySelector('input[type=file][name="file"]');
  const folderInput = form.querySelector("input[data-npm-folder]");
  // npm-pack.js is loaded after this file, so check once every script has run
  document.addEventListener("DOMContentLoaded", function () {
    if (!folderInput || !window.HubNpmPack || !window.CompressionStream) return;
    folderInput.closest(".folder-pick").hidden = false;
    input.required = false;   // a folder alone is enough
  });
  function stop(message) {
    box.hidden = false;
    r("meter").hidden = true;
    r("rows").innerHTML = "";
    r("count").textContent = "";
    r("headline").textContent = message;
  }
  // installed npm packages in the chosen folder -> tarball Files
  async function packFolder(fileList) {
    const entries = Array.prototype.map.call(fileList, function (f) {
      return { path: f.webkitRelativePath || f.name, file: f };
    });
    r("headline").textContent = t("Finding packages in {n} files…", { n: entries.length });
    const found = await window.HubNpmPack.findPackages(entries);
    const out = [];
    for (let i = 0; i < found.packages.length; i++) {
      const pkg = found.packages[i];
      r("headline").textContent = t("Packing {name}…", { name: pkg.manifest.name + " " + pkg.manifest.version });
      r("count").textContent = t("{done} / {total} packed", { done: i, total: found.packages.length });
      r("bar").style.width = Math.floor((i / found.packages.length) * 100) + "%";
      out.push(await window.HubNpmPack.pack(pkg));
    }
    return out;
  }
  form.addEventListener("submit", async function (e) {
    let files = Array.prototype.slice.call(input.files || []);
    const folder = folderInput && !folderInput.closest(".folder-pick").hidden ? folderInput.files : null;
    if (!files.length && !(folder && folder.length)) {
      if (folder) { e.preventDefault(); stop(t("Choose files or a folder to upload.")); }
      return;
    }
    e.preventDefault();
    const button = form.querySelector("button");
    if (folder && folder.length) {
      const repo = form.querySelector("select");
      if (repo && repo.selectedIndex >= 0 && /\(Python\)\s*$/.test(repo.options[repo.selectedIndex].text)) {
        stop(t("Installed npm packages go to an npm repository: choose one above."));
        return;
      }
      button.disabled = true;
      box.hidden = false;
      r("meter").hidden = false;
      r("rows").innerHTML = "";
      let packed;
      try { packed = await packFolder(folder); } catch (err) {
        button.disabled = false;
        stop(t("Could not pack the folder: {error}", { error: err.message }));
        return;
      }
      if (!packed.length) {
        button.disabled = false;
        stop(t("No installed npm packages found in that folder (a package is a folder with a package.json that has " +
               "a name and a version and is not private). Choose a node_modules folder."));
        return;
      }
      files = files.concat(packed);
    }
    button.disabled = true;
    box.hidden = false;
    r("meter").hidden = false;
    r("bar").style.width = "0%";
    r("rows").innerHTML = "";
    const rows = files.map(function (f) {
      const tr = document.createElement("tr");
      tr.innerHTML = '<td class="mono"><small>' + esc(f.name) + '</small></td><td><span class="badge">' + t("waiting") + "</span></td>";
      r("rows").appendChild(tr);
      return tr.lastChild;
    });
    let ok = 0, failed = 0, already = 0;
    const total = files.reduce(function (s, f) { return s + f.size; }, 0) || 1;
    let sent = 0;
    for (let i = 0; i < files.length; i++) {
      r("headline").textContent = t("Uploading {n} of {total}…", { n: i + 1, total: files.length });
      rows[i].innerHTML = '<span class="badge info">' + t("uploading…") + "</span>";
      const res = await sendOne(files[i], function (frac) {
        r("bar").style.width = Math.min(99, Math.floor(((sent + frac * files[i].size) / total) * 100)) + "%";
        rows[i].innerHTML = '<span class="badge info">' + t("uploading {percent}%", { percent: Math.floor(frac * 100) }) + "</span>";
      });
      sent += files[i].size;
      if (res.ok) {
        ok++;
        rows[i].innerHTML = '<span class="badge ' + (res.pending ? "warn" : "ok") + '">' + (res.pending ? t("waiting for approval") : t("uploaded")) +
          '</span> <a href="' + esc(res.url) + '">' + esc(res.package) + "</a>";
      } else if (res.duplicate) {
        already++;
        rows[i].innerHTML = '<span class="badge">' + t("already on the hub") + "</span> " + esc(res.message);
      } else {
        failed++;
        rows[i].innerHTML = '<span class="badge danger">' + t("failed") + "</span> " + esc(res.message);
      }
      r("count").textContent = t("{done} / {total} files", { done: i + 1, total: files.length });
    }
    r("bar").style.width = "100%";
    r("headline").textContent = [t("Uploaded: {n}", { n: ok })]
      .concat(already ? [t("already on the hub: {n}", { n: already })] : [])
      .concat(failed ? [t("failed: {n}", { n: failed })] : []).join(", ");
    button.disabled = false;
    input.value = "";
    if (folderInput) folderInput.value = "";
  });
});
