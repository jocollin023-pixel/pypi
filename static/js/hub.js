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
    btn.textContent = "Copied";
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
      if (!d.rows.length) { body.innerHTML = '<tr><td colspan="5" class="empty">No downloads in the last hour.</td></tr>'; return; }
      body.innerHTML = d.rows.map(function (r) {
        return '<tr class="' + (r.blocked ? "blocked" : (r.hot ? "hot" : "")) + '"><td class="mono">' + esc(r.ip) +
          '</td><td class="num">' + r.downloads + '</td><td class="num">' + r.window + '</td><td class="num">' + r.packages +
          '</td><td>' + (r.blocked ? '<span class="badge danger">blocked</span>' : (r.hot ? '<span class="badge warn">hot</span>' : "")) + "</td></tr>";
      }).join("");
      document.getElementById("live-time").textContent = new Date(d.time).toLocaleTimeString();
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
  tabs.innerHTML = '<button type="button" class="active" data-tab="write">Write</button>' +
                   '<button type="button" data-tab="preview">Preview</button>';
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
    preview.innerHTML = '<span class="muted">Loading preview…</span>';
    const body = new FormData();
    body.append("body", area.value);
    const csrf = form && form.querySelector("input[name=csrfmiddlewaretoken]");
    fetch("/forum/preview/", {method: "POST", body: body, credentials: "same-origin",
                              headers: {"X-CSRFToken": csrf ? csrf.value : ""}})
      .then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (html) { preview.innerHTML = html || '<span class="muted">Nothing to preview.</span>'; })
      .catch(function () { preview.innerHTML = '<span class="muted">Preview unavailable.</span>'; });
  });
});

// Home page: "Packages over time" line chart (cumulative packages per ecosystem), drawn as SVG.
(function () {
  const SVG = "http://www.w3.org/2000/svg";
  const SERIES = [{ key: "python", name: "Python" }, { key: "node", name: "Node" }];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function el(name, attrs, parent) {
    const n = document.createElementNS(SVG, name);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function parseDate(s) { const p = s.split("-"); return new Date(+p[0], +p[1] - 1, +p[2]); }
  function fmtDate(d, withYear) { return MONTHS[d.getMonth()] + " " + d.getDate() + (withYear ? ", " + d.getFullYear() : ""); }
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
      el("text", { class: "tick", x: m.left - 8, y: y(v) + 4, "text-anchor": "end" }, svg).textContent = v.toLocaleString();
    }
    // x ticks: up to ~6, evenly spaced over the points
    const nx = Math.max(2, Math.min(6, Math.floor(iw / 90)));
    const seen = {};
    for (let i = 0; i < nx; i++) {
      const idx = Math.round(i * (pts.length - 1) / (nx - 1)), d = dates[idx];
      if (seen[idx]) continue; seen[idx] = 1;
      const anchor = i === 0 ? "start" : i === nx - 1 ? "end" : "middle";
      el("text", { class: "tick", x: x(d), y: m.top + ih + 18, "text-anchor": anchor }, svg).textContent =
        multiYear ? MONTHS[d.getMonth()] + " " + d.getFullYear() : fmtDate(d, false);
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
        l.s.name + " " + last[l.s.key].toLocaleString();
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
      const label = (data.step === "day" ? "" : "Up to ") + fmtDate(dates[best], true);
      tip.innerHTML = '<div class="d"></div>' + SERIES.map(function (s) {
        return '<div class="r"><i class="sw ' + (s.key === "python" ? "py" : "node") + '"></i>' + s.name + "<b>" + p[s.key].toLocaleString() + "</b></div>";
      }).join("") + '<div class="r tot">Total<b>' + (p.python + p.node).toLocaleString() + "</b></div>";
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
    const fmt = function (n) { return Number(n).toLocaleString(); };
    function render(d) {
      ["imported", "skipped", "failed"].forEach(function (k) { set(k, fmt(d[k])); });
      set("count", fmt(d.done) + (d.total ? " / " + fmt(d.total) : ""));
      all("bar").forEach(function (b) {
        b.style.width = d.percent + "%";
        const meter = b.parentElement;
        if (meter.getAttribute("role") === "progressbar") meter.setAttribute("aria-valuenow", d.percent);
      });
      all("status").forEach(function (b) {
        b.textContent = d.stalled ? "stalled" : d.status;
        b.className = "badge " + (d.stalled ? "danger" : (BADGE[d.status] || ""));
      });
      if (d.stalled) {
        set("headline", "No progress for 10 minutes");
        set("current", "The server may have been restarted during the import. Files that were not reached can be imported again.");
      } else if (d.running) {
        set("headline", "Importing… " + d.percent + "%");
        set("current", d.current ? "Working on " + d.current : "Starting…");
      } else {
        set("headline", "Finished: " + fmt(d.imported) + " imported, " + fmt(d.skipped) + " skipped, " + fmt(d.failed) + " failed");
        set("current", "");
      }
      const box = el.querySelector(".import-progress");
      if (box) {
        box.classList.toggle("finished", !d.running);
        box.classList.toggle("has-failures", !d.running && d.failed > 0);
      }
      all("log").forEach(function (log) {
        const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 24;
        log.textContent = (d.log_truncated ? "… (earlier lines hidden until the job finishes)\n" : "") + (d.log || "(empty)");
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
