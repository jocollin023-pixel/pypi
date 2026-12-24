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
