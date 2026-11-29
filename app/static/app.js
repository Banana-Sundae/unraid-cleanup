"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function fmt(bytes) {
  if (bytes == null) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, n = bytes;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i >= 3 ? 2 : i ? 1 : 0)} ${u[i]}`;
}
const stat = (label, value) => `<div class="stat"><b>${value}</b><span>${esc(label)}</span></div>`;
const warnings = (ws) => (ws || []).map((w) => `<div class="warn">${esc(w)}</div>`).join("");

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) {
    init.body = JSON.stringify(opts.body);
    init.headers["Content-Type"] = "application/json";
  }
  const r = await fetch(path, init);
  if (r.status === 401) { location.href = "/login"; throw new Error("Logged out"); }
  const text = await r.text();
  const data = text ? JSON.parse(text) : null;
  if (!r.ok) throw new Error((data && data.detail) || `HTTP ${r.status}`);
  return data;
}

function setStatus(el, msg, err = false) { el.textContent = msg; el.classList.toggle("err", err); }

async function pollJob(jobId, statusEl) {
  for (;;) {
    const job = await api(`/api/jobs/${jobId}`);
    if (job.status === "done") { setStatus(statusEl, `Scan finished ${new Date(job.finished * 1000).toLocaleTimeString()}`); return job; }
    if (job.status === "error") { setStatus(statusEl, `Scan failed: ${job.error}`, true); throw new Error(job.error); }
    setStatus(statusEl, `Scanning… ${job.progress}`);
    await new Promise((r) => setTimeout(r, 1000));
  }
}

async function runScan(kind, body, statusEl, button) {
  button.disabled = true;
  try {
    const { job_id } = await api(`/api/scan/${kind}`, { method: "POST", body });
    return await pollJob(job_id, statusEl);
  } catch (e) {
    setStatus(statusEl, e.message, true);
    return null;
  } finally { button.disabled = false; }
}

// ---------------------------------------------------------------- confirm dialog
function confirmDialog(title, html, okLabel = "Confirm", danger = true) {
  const dlg = $("#dlg");
  $("#dlg-title").textContent = title;
  $("#dlg-body").innerHTML = html;
  const ok = $("#dlg-ok");
  ok.disabled = false;
  ok.textContent = okLabel;
  ok.className = danger ? "danger" : "primary";
  dlg.showModal();
  return new Promise((resolve) => {
    dlg.addEventListener("close", () => resolve(dlg.returnValue === "ok" ? $("#dlg-body") : null), { once: true });
  });
}

async function deleteFromJob(job, ids, statusEl, extra = {}) {
  const res = await api("/api/delete", { method: "POST", body: { job_id: job.id, item_ids: ids, ...extra } });
  const failed = res.results.filter((r) => !r.ok);
  const okIds = new Set(res.results.filter((r) => r.ok).map((r) => r.id));
  for (const it of job.result.items) if (okIds.has(it.id)) it.deleted = true;
  const arrFailed = (res.arr_results || []).filter((r) => !r.ok);
  setStatus(statusEl, `Removed ${okIds.size} item(s), ~${fmt(res.freed_estimate)} freed` +
    (failed.length ? ` — ${failed.length} failed: ${failed.map((f) => f.detail).join("; ")}` : ""), failed.length > 0);
  if ((res.arr_results || []).length) {
    toast(res.arr_results.map((r) => `${r.ok ? "✔" : "✖"} ${r.detail}`).join("\n"), arrFailed.length > 0);
  }
  return res;
}

// ---------------------------------------------------------------- routing
let INFO = {}, SETTINGS = {};
const PAGE_TITLES = {
  torrents: "Old torrents", dupes: "Duplicates", large: "Large shows/movies", disk: "Disk usage", plex: "Plex database",
  "settings/libraries": "Settings › Media libraries", "settings/torrents": "Settings › Torrents",
  "settings/cleanup": "Settings › Cleanup rules", "settings/connections": "Settings › Connections",
  "settings/security": "Settings › Security", "settings/advanced": "Settings › Advanced",
  health: "Server health", databases: "App databases", cache: "Cache and mover", alerts: "Alerts",
  "settings/server": "Settings › Server tools",
};
const DRAFT_PAGES = ["settings/libraries", "settings/torrents", "settings/cleanup", "settings/server"];
let currentPage = null;

function route() {
  let page = location.hash.replace(/^#\/?/, "") || "torrents";
  if (page === "settings") page = "settings/libraries";
  if (page === "ncdu") page = "disk";
  if (!PAGE_TITLES[page]) page = "torrents";
  // Leaving the editable settings pages with unsaved edits?
  if (currentPage && DRAFT_PAGES.includes(currentPage) && !DRAFT_PAGES.includes(page) &&
      window.settingsDirty && window.settingsDirty()) {
    if (!confirm("You have unsaved settings changes. Leave without saving?")) {
      history.replaceState(null, "", `#/${currentPage}`);
      return;
    }
    window.settingsDiscard();
  }
  currentPage = page;
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === `page-${page}`));
  $$("#sidebar nav a").forEach((a) => {
    const target = a.dataset.page;
    a.classList.toggle("active", target === page || (target === "settings" && page.startsWith("settings/")));
  });
  $("#sidebar").classList.toggle("in-settings", page.startsWith("settings/"));
  $("#page-title").textContent = PAGE_TITLES[page];
  $("#settings-actions").hidden = !DRAFT_PAGES.includes(page);
  document.title = `${PAGE_TITLES[page]} · Unraid Tools`;
  if (window.onSettingsPage) window.onSettingsPage(page);
  if (window.onServerPage) window.onServerPage(page);
}
window.addEventListener("hashchange", route);

// Mobile: the sidebar is a drawer opened by the hamburger button in the page bar.
function setNav(open) {
  document.body.classList.toggle("nav-open", open);
  $("#nav-backdrop").hidden = !open;
  $("#nav-toggle").setAttribute("aria-expanded", String(open));
  $("#nav-toggle").setAttribute("aria-label", open ? "Close menu" : "Open menu");
}
$("#nav-toggle").addEventListener("click", () => setNav(!document.body.classList.contains("nav-open")));
$("#nav-backdrop").addEventListener("click", () => setNav(false));
$("#sidebar nav").addEventListener("click", (e) => { if (e.target.closest("a")) setNav(false); });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && document.body.classList.contains("nav-open")) setNav(false);
});
matchMedia("(min-width: 801px)").addEventListener("change", (e) => { if (e.matches) setNav(false); });

// ================================================================= TORRENTS
let tJob = null;
const T_OFF_KEY = "uc.torrentFoldersOff";
const baseName = (p) => p.replace(/\/+$/, "").split("/").pop() || p;

function renderTorrentFolders() {
  const dirs = (SETTINGS && SETTINGS.torrent_dirs) || [];
  const off = new Set(JSON.parse(localStorage.getItem(T_OFF_KEY) || "[]"));
  $("#t-folders").innerHTML = dirs.length
    ? dirs.map((d) => `<label class="pick" title="${esc(d)}"><input type="checkbox" class="t-folder" value="${esc(d)}"
        ${off.has(d) ? "" : "checked"}> ${esc(baseName(d))}</label>`).join("")
    : `<span class="warn-text">No torrent folders yet.</span>`;
  $$(".t-folder").forEach((c) => c.addEventListener("change", () => {
    const now = new Set(JSON.parse(localStorage.getItem(T_OFF_KEY) || "[]"));
    if (c.checked) now.delete(c.value); else now.add(c.value);
    localStorage.setItem(T_OFF_KEY, JSON.stringify([...now]));
  }));
}

$("#t-scan").addEventListener("click", async () => {
  const folders = $$(".t-folder:checked").map((c) => c.value);
  if (!(SETTINGS.torrent_dirs || []).length) {
    return setStatus($("#t-status"), "Add your torrent folders in Settings › Torrents first.", true);
  }
  if (!folders.length) return setStatus($("#t-status"), "Tick at least one folder to scan.", true);
  const job = await runScan("torrents", { max_age_days: Number($("#t-age").value), folders }, $("#t-status"), $("#t-scan"));
  if (job) { tJob = job; renderTorrents(); }
});

// Space freed by deleting a set of items, counting files shared between torrent items
// (a download and its cross-seed) only when every item holding them is gone.
function tFrees(ids) {
  const byId = Object.fromEntries(tJob.result.items.map((i) => [i.id, i]));
  const gone = new Set([...ids, ...tJob.result.items.filter((i) => i.deleted).map((i) => i.id)]);
  const before = new Set(tJob.result.items.filter((i) => i.deleted).map((i) => i.id));
  const groupSize = (set) => (tJob.result.shared_groups || [])
    .filter((g) => g.items.every((k) => set.has(k))).reduce((a, g) => a + g.size, 0);
  return [...ids].reduce((a, k) => a + (byId[k] && !byId[k].deleted ? byId[k].freeable : 0), 0)
    + groupSize(gone) - groupSize(before);
}

function renderTorrents() {
  const { items, kept = [], summary, warnings: ws } = tJob.result;
  const many = (summary.folders || []).length > 1;
  $("#t-summary").innerHTML = warnings(ws) +
    stat(`items older than ${summary.max_age_days} days`, summary.matched) +
    stat("total size", fmt(summary.matched_size)) +
    stat("space freed if all deleted", fmt(summary.matched_freeable)) +
    stat("newer items kept", `${summary.newer_kept} (${fmt(summary.newer_kept_size)})`);

  if (!items.length) {
    $("#t-results").innerHTML = `<p class="muted">Nothing older than ${summary.max_age_days} days.${kept.length ? " See what was kept back below." : ""}</p>`;
    $("#t-actions").hidden = true;
  } else {
    $("#t-results").innerHTML = `<table class="sticky-head"><thead><tr>
        <th style="width:32px"><input type="checkbox" id="t-all" title="Select all"></th><th>Name</th>
        <th class="num">Size</th><th class="num">Frees</th><th class="num">Files</th><th class="num">Age (days)</th></tr></thead><tbody>
      ${items.map((it) => `<tr class="${it.deleted ? "deleted" : ""}">
        <td><input type="checkbox" class="t-sel" value="${it.id}" ${it.deleted ? "disabled" : ""}></td>
        <td class="name">${it.is_dir ? "📁" : "📄"} ${esc(it.name)}
          ${many ? `<span class="badge" title="${esc(it.folder)}">${esc(baseName(it.folder))}</span>` : ""}
          ${it.linked_library ? `<span class="badge link" title="Also hardlinked outside the scanned folders (usually your library) — deleting this copy doesn't free that space">${it.linked_library} hardlinked elsewhere</span>` : ""}
          ${it.shared_size ? `<span class="badge tracked" title="Hardlinked with another torrent item (e.g. a cross-seed). Freed only when both are deleted.">shares ${fmt(it.shared_size)}</span>` : ""}</td>
        <td class="num">${fmt(it.size)}</td><td class="num">${fmt(it.freeable)}</td>
        <td class="num">${it.files}</td><td class="num">${it.age_days}</td></tr>`).join("")}
      </tbody></table>`;
    $("#t-all").addEventListener("change", (e) => tSetAll(e.target.checked));
    $$(".t-sel").forEach((c) => c.addEventListener("change", tSel));
    $("#t-actions").hidden = false;
  }

  $("#t-kept").innerHTML = kept.length ? `<details class="kept">
      <summary>Kept back: ${kept.length} item${kept.length === 1 ? "" : "s"} newer than ${summary.max_age_days} days (${fmt(summary.newer_kept_size)})</summary>
      <table><thead><tr><th>Name</th><th class="num">Size</th><th class="num">Age (days)</th><th>Newest file (why it's kept)</th></tr></thead><tbody>
      ${kept.slice(0, 500).map((k) => `<tr><td class="name">${esc(k.name)}
          ${many ? `<span class="badge">${esc(baseName(k.folder))}</span>` : ""}</td>
        <td class="num">${fmt(k.size)}</td><td class="num">${k.age_days}</td>
        <td class="name muted small">${esc(k.newest_file)}</td></tr>`).join("")}
      </tbody></table>${kept.length > 500 ? `<p class="muted small">Showing the newest 500.</p>` : ""}</details>` : "";
  tSel();
}
function tSetAll(on) {
  $$(".t-sel:not(:disabled)").forEach((c) => (c.checked = on));
  tSel();
}
$("#t-selall").addEventListener("click", () => tSetAll(true));
$("#t-selnone").addEventListener("click", () => tSetAll(false));
function tSelected() {
  const ids = new Set($$(".t-sel:checked").map((c) => c.value));
  return tJob.result.items.filter((it) => ids.has(it.id));
}
function tSel() {
  if (!tJob) return;
  const s = tSelected();
  const boxes = $$(".t-sel:not(:disabled)");
  if ($("#t-all")) {
    $("#t-all").checked = boxes.length > 0 && boxes.every((c) => c.checked);
    $("#t-all").indeterminate = s.length > 0 && !$("#t-all").checked;
  }
  $("#t-selinfo").textContent = `${s.length} selected · ${fmt(s.reduce((a, x) => a + x.size, 0))} · frees ~${fmt(tFrees(new Set(s.map((x) => x.id))))}`;
  $("#t-delete").disabled = !s.length;
}
$("#t-delete").addEventListener("click", async () => {
  const s = tSelected();
  const frees = tFrees(new Set(s.map((x) => x.id)));
  const ok = await confirmDialog(`Delete ${s.length} torrent item(s)?`,
    `<p>${INFO.trash_dir ? `They will be moved to <code>${esc(INFO.trash_dir)}</code>.` : "<b>This permanently deletes them.</b>"}
     Total ${fmt(s.reduce((a, x) => a + x.size, 0))}, frees ~${fmt(frees)}.</p>
     <p class="muted">If your torrent client is still seeding these it will show them as missing — remove them there too.</p>
     <ul>${s.map((x) => `<li>${esc(x.name)} — ${fmt(x.size)}</li>`).join("")}</ul>`, "Delete");
  if (!ok) return;
  try { await deleteFromJob(tJob, s.map((x) => x.id), $("#t-status")); } catch (e) { setStatus($("#t-status"), e.message, true); }
  renderTorrents();
});

// ================================================================= DUPES
let dJob = null;
const ARR_NAME = { sonarr: "Sonarr", radarr: "Radarr" };
// Filled badge = the item is in that Sonarr/Radarr instance (blue HD, purple 4K)
const instBadge = (name, is4k, kind) =>
  `<span class="badge arr${is4k ? " k4" : ""}" title="In ${esc(name)}${kind ? ` (${ARR_NAME[kind]})` : ""}">● ${esc(name)}</span>`;
const D_OPTS_KEY = "uc.dupeDeleteOpts";
$("#d-scan").addEventListener("click", async () => {
  const job = await runScan($("#d-media").value, { cross_library: $("#d-cross").checked }, $("#d-status"), $("#d-scan"));
  if (job) { dJob = job; renderDupes(); }
});

function renderDupes() {
  const { items, groups, summary, warnings: ws } = dJob.result;
  const byId = Object.fromEntries(items.map((i) => [i.id, i]));
  $("#d-summary").innerHTML = warnings(ws) +
    stat("duplicate groups", summary.groups) +
    stat("reclaimable (keep best of each)", fmt(summary.reclaimable)) +
    stat(summary.media === "tv" ? "Sonarr check" : "Radarr check", summary.arr_checked ? "✔ on" : "off");
  if (!groups.length) { $("#d-results").innerHTML = `<p class="muted">No duplicates found. 🎉</p>`; $("#d-actions").hidden = true; return; }
  $("#d-results").innerHTML = groups.map((g, gi) => `
    <div class="group" data-g="${gi}">
      <h4><span>${esc(g.label)} ${g.multipart ? `<span class="badge bad" title="Filenames look like CD1/CD2 parts — probably NOT duplicates">multi-part?</span>` : ""}
          ${(g.arr_targets || []).map((t) => instBadge(t.instance, t.is_4k, t.kind)).join("")}
          ${g.unmonitored ? `<span class="badge">unmonitored</span>` : ""}</span>
        <span class="group-actions"><span class="muted">reclaim ${fmt(g.reclaimable)}</span>
          ${(g.arr_targets || []).length && !g.unmonitored ? `<button class="small-btn d-unmon" data-g="${g.id}"
            title="Unmonitor this ${summary.media === "tv" ? "episode in Sonarr" : "movie in Radarr"} so it isn't downloaded again">Unmonitor</button>` : ""}</span></h4>
      <table><tbody>${g.file_ids.map((id) => { const f = byId[id]; return `
        <tr class="${f.deleted ? "deleted" : ""}">
          <td style="width:28px"><input type="checkbox" class="d-sel" value="${f.id}" data-g="${gi}" ${f.deleted ? "disabled" : ""}></td>
          <td class="name">${esc(f.name)}
            ${f.best ? `<span class="badge best">best</span>` : ""}
            ${f.tracked === true ? `<span class="badge tracked">tracked</span>` : f.tracked === false ? `<span class="badge orphan">untracked</span>` : ""}
            ${f.nlink > 1 ? `<span class="badge link" title="Hardlinked (e.g. to a torrent) — deleting won't free space until the other link is gone">hardlinked</span>` : ""}
            <div class="muted" style="font-size:12px">${esc(f.library)}/${esc(f.rel_dir)}</div></td>
          <td class="num">${esc(f.resolution)}</td>
          <td class="num">${fmt(f.size)}</td>
          <td class="num muted">${new Date(f.mtime * 1000).toLocaleDateString()}</td></tr>`; }).join("")}
      </tbody></table></div>`).join("");
  $$(".d-sel").forEach((c) => c.addEventListener("change", dSel));
  $$(".d-unmon").forEach((b) => b.addEventListener("click", () => dUnmonitor(groups.find((g) => g.id === b.dataset.g))));
  $("#d-actions").hidden = false;
  dSel();
}
function dSelected() {
  const ids = new Set($$(".d-sel:checked").map((c) => c.value));
  return dJob ? dJob.result.items.filter((it) => ids.has(it.id)) : [];
}
function dSel() {
  const s = dSelected();
  $("#d-selinfo").textContent = `${s.length} selected · ${fmt(s.reduce((a, x) => a + x.size, 0))}`;
  $("#d-delete").disabled = !s.length;
}
function autoSelect(pred) {
  if (!dJob) return;
  const byId = Object.fromEntries(dJob.result.items.map((i) => [i.id, i]));
  dJob.result.groups.forEach((g) => {
    if (g.multipart) return;
    g.file_ids.forEach((id) => {
      const box = $(`.d-sel[value="${id}"]`);
      if (box && !box.disabled) box.checked = pred(byId[id], g);
    });
  });
  dSel();
}
$("#d-auto").addEventListener("click", () => autoSelect((f) => !f.best));
$("#d-auto-untracked").addEventListener("click", () => autoSelect((f, g) => {
  // only when the group has a tracked file to keep
  const byId = Object.fromEntries(dJob.result.items.map((i) => [i.id, i]));
  return f.tracked === false && g.file_ids.some((id) => byId[id].tracked === true);
}));
$("#d-clear").addEventListener("click", () => { $$(".d-sel").forEach((c) => (c.checked = false)); dSel(); });
$("#d-selall").addEventListener("click", () => autoSelect((f) => !f.best));
$("#d-selnone").addEventListener("click", () => { $$(".d-sel").forEach((c) => (c.checked = false)); dSel(); });

$("#d-delete").addEventListener("click", async () => {
  const s = dSelected();
  const selIds = new Set(s.map((x) => x.id));
  const byId = Object.fromEntries(dJob.result.items.map((i) => [i.id, i]));
  const touched = dJob.result.groups.filter((g) => g.file_ids.some((id) => selIds.has(id)));
  const wiped = touched.filter((g) => g.file_ids.every((id) => selIds.has(id) || byId[id].deleted));
  const managed = touched.some((g) => (g.arr_targets || []).length);
  const app = dJob.result.summary.media === "tv" ? "Sonarr" : "Radarr";
  const what = dJob.result.summary.media === "tv" ? "episodes" : "movies";
  const deletingTracked = s.some((f) => f.tracked === true);
  const opts = JSON.parse(localStorage.getItem(D_OPTS_KEY) || '{"rescan":true,"unmonitor":false}');
  const body = await confirmDialog(`Delete ${s.length} duplicate file(s)?`,
    `${wiped.length ? `<div class="warn">⚠ Every copy would be removed for: ${wiped.map((g) => esc(g.label)).join(", ")}</div>` : ""}
     <p>${INFO.trash_dir ? `Files will be moved to <code>${esc(INFO.trash_dir)}</code>.` : "<b>This permanently deletes them.</b>"}
       Total ${fmt(s.reduce((a, x) => a + x.size, 0))}.</p>
     <ul>${s.map((x) => `<li>${esc(x.name)} — ${fmt(x.size)}${x.tracked ? ` <b>(the copy ${app} tracks)</b>` : ""}</li>`).join("")}</ul>
     ${managed ? `
       <label><input type="checkbox" id="o-rescan" ${opts.rescan ? "checked" : ""}> Rescan in ${app} afterwards so it picks up the remaining file</label>
       ${deletingTracked ? `<div class="hint">You're deleting a copy ${app} tracks — a rescan lets it register the copy that's left.</div>` : ""}
       <label><input type="checkbox" id="o-unmon" ${opts.unmonitor ? "checked" : ""}> Unmonitor these ${what} in ${app} so duplicates aren't downloaded again</label>`
       : `<p class="muted small">None of these are matched to ${app}, so there's nothing to rescan or unmonitor.</p>`}`, "Delete");
  if (!body) return;
  const extra = managed ? { rescan: $("#o-rescan", body).checked, unmonitor: $("#o-unmon", body).checked } : {};
  if (managed) localStorage.setItem(D_OPTS_KEY, JSON.stringify(extra));
  try {
    const res = await deleteFromJob(dJob, s.map((x) => x.id), $("#d-status"), extra);
    if (extra.unmonitor && (res.arr_results || []).some((r) => r.ok)) touched.forEach((g) => (g.unmonitored = true));
  } catch (e) { setStatus($("#d-status"), e.message, true); }
  renderDupes();
});

async function dUnmonitor(g) {
  const app = dJob.result.summary.media === "tv" ? "Sonarr" : "Radarr";
  const thing = dJob.result.summary.media === "tv" ? "this episode" : "this movie";
  const ok = await confirmDialog(`Unmonitor ${g.label}?`,
    `<p>${app} will stop searching for and upgrading ${thing}, so it won't download another copy.
      Files stay where they are. You can re-monitor it in ${app} at any time.</p>
     <p class="muted small">${g.arr_targets.map((t) => esc(t.instance)).join(", ")}</p>`, "Unmonitor", false);
  if (!ok) return;
  try {
    const res = await api("/api/dupes/unmonitor", { method: "POST", body: { job_id: dJob.id, group_ids: [g.id] } });
    const bad = res.arr_results.filter((r) => !r.ok);
    toast(res.arr_results.map((r) => `${r.ok ? "✔" : "✖"} ${r.detail}`).join("\n"), bad.length > 0);
    if (res.arr_results.some((r) => r.ok)) g.unmonitored = true;
  } catch (e) { setStatus($("#d-status"), e.message, true); }
  renderDupes();
}

// ================================================================= LARGE FOLDERS
let lJob = null;
const L_MEDIA_KEY = "uc.largeMedia";
const ARR_LABEL = ARR_NAME;

(function initLargeMedia() {
  const saved = JSON.parse(localStorage.getItem(L_MEDIA_KEY) || '["tv","movies"]');
  $$(".l-media").forEach((c) => {
    c.checked = saved.includes(c.value);
    c.addEventListener("change", () =>
      localStorage.setItem(L_MEDIA_KEY, JSON.stringify($$(".l-media:checked").map((x) => x.value))));
  });
})();

$("#l-scan").addEventListener("click", async () => {
  const media = $$(".l-media:checked").map((c) => c.value);
  if (!media.length) return setStatus($("#l-status"), "Tick TV, Movies or both.", true);
  const job = await runScan("large", { min_gb: Number($("#l-min").value), media }, $("#l-status"), $("#l-scan"));
  if (job) { lJob = job; renderLarge(); }
});
$("#l-filter").addEventListener("change", () => lJob && renderLarge());
$("#l-search").addEventListener("input", () => lJob && renderLarge());

function arrState(x) {
  return !x.configured ? "not set up" : x.ok === false ? "✖ error" : x.ok ? "✔ connected" : "—";
}

const lOpen = new Set();   // expanded group / version ids, kept across re-renders

function versionsOf(g) { return g.versions || [g]; }   // older scans had no groups

function managedCell(v) {
  const a = v.arr;
  if (v.removed) return `<span class="badge">removed</span>`;
  if (!a) return `<span class="badge orphan">not in ${v.media === "tv" ? "Sonarr" : "Radarr"}</span>`;
  return `<a href="${esc(a.link)}" target="_blank" rel="noopener">${esc(a.title)}${a.year ? ` (${a.year})` : ""}</a>
    ${instBadge(a.instance, a.is_4k, a.kind)}
    ${a.monitored ? `<span class="badge tracked">monitored</span>` : `<span class="badge">unmonitored</span>`}`;
}

function versionActions(v) {
  return (v.arr && !v.removed ? `<button class="danger small-btn l-del" data-v="${v.id}">Delete in ${ARR_LABEL[v.arr.kind]}…</button> ` : "") +
    `<button class="small-btn l-explore" data-path="${esc(v.path)}" title="See what's taking the space in this folder">Explore</button>`;
}

function seasonRows(v, parentKey, indent, forceHidden = false) {
  if (v.media !== "tv") return "";
  const a = v.arr;
  return v.seasons.map((se) => {
    const ss = a && se.number != null ? (a.seasons || {})[String(se.number)] : null;
    const canDel = a && se.number != null && ss && !v.removed && !se.removed;
    return `<tr class="sub" data-parent="${parentKey}" ${lOpen.has(parentKey) && !forceHidden ? "" : "hidden"}>
      <td style="padding-left:${indent}px">↳ ${esc(se.name)} ${ss ? (ss.monitored ? `<span class="badge tracked">monitored</span>` : `<span class="badge">unmonitored</span>`) : ""}
        ${se.removed ? `<span class="badge">files deleted</span>` : ""}</td>
      <td class="num">${fmt(se.size)}</td><td class="num">${se.files}</td><td></td>
      <td>${canDel ? `<button class="small-btn l-sdel" data-v="${v.id}" data-season="${se.number}">Delete season files…</button>` : ""}</td></tr>`;
  }).join("");
}

const qBadge = (v) => v.is_4k ? `<span class="badge k4">4K</span>` : `<span class="badge">HD</span>`;
const arrow = (key) => (lOpen.has(key) ? "▾" : "▸");

function renderLarge() {
  const { items, summary, warnings: ws } = lJob.result;
  const media = summary.media || ["tv"];
  const label = media.length === 2 ? "shows & movies" : media[0] === "tv" ? "shows" : "movies";
  $("#l-summary").innerHTML = warnings(ws) +
    stat(`${label} over ${summary.min_gb} GB`, summary.count) +
    stat("combined size", fmt(summary.total)) +
    stat("managed by Sonarr/Radarr", `${summary.matched ?? 0} of ${summary.count}`) +
    (media.includes("tv") ? stat("Sonarr", arrState(summary.sonarr || {})) : "") +
    (media.includes("movies") ? stat("Radarr", arrState(summary.radarr || {})) : "");

  const filter = $("#l-filter").value;
  const words = $("#l-search").value.toLowerCase().split(/\s+/).filter(Boolean);
  const haystack = (g) => [g.title, ...versionsOf(g).flatMap((v) => [v.name, baseName(v.library), v.arr && v.arr.title, v.arr && v.arr.instance])]
    .filter(Boolean).join(" ").toLowerCase();
  const shown = items.filter((g) => {
    const vs = versionsOf(g);
    const ok = filter === "all" || (filter === "unmanaged" ? vs.some((v) => !v.arr) : vs.some((v) => v.arr));
    return ok && words.every((w) => haystack(g).includes(w));
  });
  if (!items.length) { $("#l-results").innerHTML = `<p class="muted">Nothing over ${summary.min_gb} GB.</p>`; return; }
  if (!shown.length) { $("#l-results").innerHTML = `<p class="muted">Nothing matches${words.length ? ` "${esc($("#l-search").value)}"` : " this filter"}.</p>`; return; }

  const rows = shown.map((g) => {
    const vs = versionsOf(g);
    const kind = g.media === "tv" ? "TV" : "Movie";
    const allRemoved = vs.every((v) => v.removed);
    if (vs.length === 1) {
      // one version: the group row is the version row
      const v = vs[0], key = `v${v.id}`, canExpand = v.media === "tv" && v.seasons.length;
      return `<tr class="${canExpand ? "clickable " : ""}l-toggle ${allRemoved ? "deleted" : ""}" data-key="${key}">
        <td class="name">${canExpand ? arrow(key) + " " : ""}<b>${esc(g.title || v.name)}</b>${g.year ? ` (${g.year})` : ""}
          <span class="badge">${kind}</span> ${qBadge(v)}
          <div class="muted small" title="${esc(v.path)}">${esc(v.name)} · in ${esc(baseName(v.library))}</div></td>
        <td class="num">${fmt(v.size)}</td><td class="num">${v.files}</td>
        <td>${managedCell(v)}</td><td class="nowrap">${versionActions(v)}</td></tr>${seasonRows(v, key, 28)}`;
    }
    const gk = g.id;
    const vrows = vs.map((v) => {
      const key = `v${v.id}`, canExpand = v.media === "tv" && v.seasons.length;
      return `<tr class="sub ver ${canExpand ? "clickable " : ""}l-toggle ${v.removed ? "deleted" : ""}" data-key="${key}" data-parent="${gk}" ${lOpen.has(gk) ? "" : "hidden"}>
        <td class="name" style="padding-left:28px">${canExpand ? arrow(key) + " " : ""}${qBadge(v)} ${esc(v.name)}
          <div class="muted small" title="${esc(v.path)}">in ${esc(baseName(v.library))}</div></td>
        <td class="num">${fmt(v.size)}</td><td class="num">${v.files}</td>
        <td>${managedCell(v)}</td><td class="nowrap">${versionActions(v)}</td></tr>
        ${seasonRows(v, key, 56, !lOpen.has(gk))}`;
    }).join("");
    return `<tr class="clickable l-toggle group-row ${allRemoved ? "deleted" : ""}" data-key="${gk}">
      <td class="name">${arrow(gk)} <b>${esc(g.title)}</b>${g.year ? ` (${g.year})` : ""} <span class="badge">${kind}</span>
        ${g.has_4k ? `<span class="badge k4">4K</span>` : ""}${g.has_hd ? `<span class="badge">HD</span>` : ""}
        <div class="muted small">${vs.length} versions</div></td>
      <td class="num">${fmt(g.size)}</td><td class="num">${g.files}</td>
      <td>${vs.filter((v) => v.arr).map((v) => instBadge(v.arr.instance, v.arr.is_4k, v.arr.kind)).join("") || `<span class="badge orphan">not managed</span>`}</td>
      <td class="nowrap">${vs.some((v) => v.arr && !v.removed)
        ? `<button class="danger small-btn l-delall" data-g="${g.id}">Delete all versions…</button>` : ""}</td></tr>${vrows}`;
  }).join("");

  $("#l-results").innerHTML = `<table class="sticky-head"><thead><tr><th>Show / movie</th><th class="num">Size</th>
      <th class="num">Files</th><th>Managed by</th><th>Actions</th></tr></thead><tbody>${rows}</tbody></table>
    ${shown.length < items.length ? `<p class="muted small">Showing ${shown.length} of ${items.length}.</p>` : ""}`;

  const byV = Object.fromEntries(items.flatMap((g) => versionsOf(g)).map((v) => [v.id, v]));
  $$(".l-toggle.clickable").forEach((row) => row.addEventListener("click", (e) => {
    if (e.target.closest("button,a")) return;
    const key = row.dataset.key;
    if (lOpen.has(key)) lOpen.delete(key); else lOpen.add(key);
    renderLarge();
  }));
  $$(".l-del").forEach((b) => b.addEventListener("click", () => arrDelete(byV[b.dataset.v])));
  $$(".l-delall").forEach((b) => b.addEventListener("click", () => arrDeleteAll(items.find((g) => g.id === b.dataset.g))));
  $$(".l-sdel").forEach((b) => b.addEventListener("click", () => sonarrDeleteSeason(byV[b.dataset.v], Number(b.dataset.season))));
  $$(".l-explore").forEach((b) => b.addEventListener("click", () => window.exploreFolder(b.dataset.path)));
}

async function arrDelete(it) {
  const a = it.arr, app = ARR_LABEL[a.kind];
  const what = a.kind === "sonarr" ? "series" : "movie";
  const exclusion = a.kind === "sonarr" ? "Add import list exclusion (stop lists re-adding it)"
    : "Add exclusion (stop lists and searches re-adding it)";
  const is4k = !!(it.is_4k || a.is_4k);
  // The same show/movie in your other instances (e.g. a synced HD + 4K pair)
  let others = { matches: [], errors: [] };
  setStatus($("#l-status"), `Checking your other ${app} instances…`);
  try { others = await api(`/api/arr/counterparts?kind=${a.kind}&instance=${encodeURIComponent(a.instance)}&id=${a.id}`); }
  catch (e) { others.errors = [e.message]; }
  setStatus($("#l-status"), "");

  const profileOpt = (m, i) => {
    if (!is4k || !m.profiles || !m.profiles.length) return "";
    const target = m.fallback_profile_id ?? (m.profiles.find((p) => !/uhd|ultra|4k|2160/i.test(p.name)) || m.profiles[0]).id;
    return `<div class="profile-opt">
      <label><input type="checkbox" class="o-prof" data-i="${i}" ${m.profile_is_4k && m.fallback_profile_id != null ? "checked" : ""}>
        Keep it in <b>${esc(m.instance)}</b> but change its profile from <b>${esc(m.profile_name || "?")}</b> to</label>
      <select class="o-prof-sel" data-i="${i}">${m.profiles.map((p) => `<option value="${p.id}" ${p.id === target ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
      ${m.profile_is_4k ? `<div class="muted small">${esc(m.profile_name)} is a 4K profile, so ${esc(m.instance)} would keep syncing/grabbing 4K.</div>`
        : `<div class="muted small">${esc(m.profile_name || "Its profile")} isn't marked as 4K — probably no change needed.</div>`}
    </div>`;
  };
  const otherHtml = others.matches.length ? `
     <div class="also-box">
       <p><b>Also in ${others.matches.length > 1 ? "these instances" : "another instance"}.</b>
         If they're synced, deleting from only one makes the other re-add it.</p>
       ${others.matches.map((m, i) => `<div class="also-item"><label><input type="checkbox" class="o-also" data-i="${i}">
         Also delete from <b>${esc(m.instance)}</b>${m.is_4k ? ` <span class="badge k4">4K</span>` : ""} —
         ${esc(m.title)}${m.year ? ` (${m.year})` : ""}${m.size_on_disk != null ? `, ${fmt(m.size_on_disk)} on disk` : ""}</label>
         ${profileOpt(m, i)}</div>`).join("")}
       <p class="muted small">The delete-files and exclusion choices above apply to anything ticked here too.</p>
     </div>` : "";
  const errHtml = others.errors.length ? `<div class="warn small">Couldn't check every instance: ${others.errors.map(esc).join("; ")}</div>` : "";
  const dlgPromise = confirmDialog(`Delete "${a.title}"${is4k ? " (4K)" : ""} from ${app} (${a.instance})?`,
    `<p>Folder: <code>${esc(it.path)}</code> — ${fmt(it.size)} on disk.</p>
     <label><input type="checkbox" id="o-files" checked> Delete files from disk</label>
     <label><input type="checkbox" id="o-excl"> ${exclusion}</label>
     ${otherHtml}${errHtml}`, `Delete ${what}`);
  // deleting a copy entirely makes changing its profile pointless
  $$("#dlg-body .o-also").forEach((c) => c.addEventListener("change", () => {
    const p = $(`#dlg-body .o-prof[data-i="${c.dataset.i}"]`);
    if (p) { p.disabled = c.checked; if (c.checked) p.checked = false; }
  }));
  const body = await dlgPromise;
  if (!body) return;
  const opts = { delete_files: $("#o-files", body).checked, add_exclusion: $("#o-excl", body).checked };
  const targets = [{ instance: a.instance, id: a.id, title: a.title }].concat(
    $$(".o-also:checked", body).map((c) => others.matches[Number(c.dataset.i)]));
  const profiles = $$(".o-prof:checked", body).map((c) => ({
    m: others.matches[Number(c.dataset.i)], pid: Number($(`.o-prof-sel[data-i="${c.dataset.i}"]`, body).value) }));
  const done = [], failed = [];
  for (const t of targets) {
    try {
      if (a.kind === "sonarr") await api("/api/sonarr/delete-series", { method: "POST", body: { ...opts, instance: t.instance, series_id: t.id } });
      else await api("/api/radarr/delete-movie", { method: "POST", body: { ...opts, instance: t.instance, movie_id: t.id } });
      done.push(`deleted in ${t.instance}`);
      lJob.result.items.flatMap((g) => versionsOf(g)).forEach((x) => {
        if (x.arr && x.arr.kind === a.kind && x.arr.instance === t.instance && x.arr.id === t.id) x.removed = true;
      });
    } catch (e) { failed.push(`${t.instance}: ${e.message}`); }
  }
  for (const { m, pid } of profiles) {
    try {
      const r = await api("/api/arr/set-profile", { method: "POST", body: { kind: a.kind, instance: m.instance, id: m.id, profile_id: pid } });
      done.push(`${m.instance} ${r.detail}`);
    } catch (e) { failed.push(`${m.instance} profile: ${e.message}`); }
  }
  setStatus($("#l-status"), (done.length ? `"${a.title}": ${done.join(", ")}.` : "") +
    (failed.length ? ` Failed — ${failed.join("; ")}` : ""), failed.length > 0);
  renderLarge();
}

async function arrDeleteAll(g) {
  const vs = versionsOf(g);
  const managed = vs.filter((v) => v.arr && !v.removed);
  const app = g.media === "tv" ? "Sonarr" : "Radarr";
  const exclusion = g.media === "tv" ? "Add import list exclusion (stop lists re-adding it)"
    : "Add exclusion (stop lists and searches re-adding it)";
  const rows = vs.map((v, i) => v.arr && !v.removed
    ? `<label><input type="checkbox" class="o-ver" data-i="${i}" checked> ${v.is_4k ? `<span class="badge k4">4K</span>` : `<span class="badge">HD</span>`}
        <b>${esc(v.arr.instance)}</b> — ${esc(v.name)}, ${fmt(v.size)}</label>`
    : `<div class="muted small">${v.is_4k ? "4K" : "HD"} — ${esc(v.name)}, ${fmt(v.size)}:
        ${v.removed ? "already removed" : `not in ${app}, so it can't be deleted here (use Explore)`}</div>`).join("");
  const body = await confirmDialog(`Delete "${g.title}" — all versions?`,
    `<p>Each ticked version is deleted through the ${app} instance that manages it.</p>
     <div class="also-box">${rows}</div>
     <label><input type="checkbox" id="o-files" checked> Delete files from disk</label>
     <label><input type="checkbox" id="o-excl"> ${exclusion}</label>`, `Delete ${managed.length > 1 ? "all ticked" : "it"}`);
  if (!body) return;
  const opts = { delete_files: $("#o-files", body).checked, add_exclusion: $("#o-excl", body).checked };
  const chosen = $$(".o-ver:checked", body).map((c) => vs[Number(c.dataset.i)]);
  if (!chosen.length) return setStatus($("#l-status"), "Nothing was ticked, so nothing was deleted.");
  const done = [], failed = [];
  for (const v of chosen) {
    const a = v.arr;
    try {
      if (a.kind === "sonarr") await api("/api/sonarr/delete-series", { method: "POST", body: { ...opts, instance: a.instance, series_id: a.id } });
      else await api("/api/radarr/delete-movie", { method: "POST", body: { ...opts, instance: a.instance, movie_id: a.id } });
      v.removed = true;
      done.push(a.instance);
    } catch (e) { failed.push(`${a.instance}: ${e.message}`); }
  }
  setStatus($("#l-status"), (done.length ? `Deleted "${g.title}" in ${done.join(" and ")}.` : "") +
    (failed.length ? ` Failed — ${failed.join("; ")}` : ""), failed.length > 0);
  renderLarge();
}

async function sonarrDeleteSeason(it, season) {
  const s = it.arr, se = it.seasons.find((x) => x.number === season);
  const body = await confirmDialog(`Delete season ${season} of "${s.title}"?`,
    `<p>Sonarr (${esc(s.instance)}) will delete the episode files for this season (${fmt(se.size)}). The series stays in Sonarr.</p>
     <label><input type="checkbox" id="o-unmon" checked> Unmonitor the season so Sonarr doesn't re-download it</label>`, "Delete season files");
  if (!body) return;
  try {
    const r = await api("/api/sonarr/delete-season", { method: "POST", body: {
      instance: s.instance, series_id: s.id, season_number: season, unmonitor: $("#o-unmon", body).checked } });
    se.removed = true;
    if (s.seasons[String(season)] && $("#o-unmon", body).checked) s.seasons[String(season)].monitored = false;
    setStatus($("#l-status"), `Sonarr deleted ${r.deleted_files} file(s) from season ${season} of "${s.title}".`);
  } catch (e) { setStatus($("#l-status"), e.message, true); }
  renderLarge();
}

// ================================================================= DISK USAGE
let uJob = null, uPath = null, uData = null;
const uSel = new Set();                       // selected paths (always a subset of the shown rows)
const uSort = { key: "size", dir: "desc" };
const uFilt = { sizeMin: null, sizeMax: null, pctMin: null, pctMax: null, filesMin: null, filesMax: null, dirs: true, files: true };
const UNITS = { MB: 1024 ** 2, GB: 1024 ** 3, TB: 1024 ** 4 };
const DU_COLS = {
  size: { label: "Size", num: true },
  pct: { label: "%", num: true },
  name: { label: "Name" },
  files: { label: "Files", num: true },
};

async function duScan(path) {
  if (path) $("#du-path").value = path;
  const job = await runScan("tree", { path: $("#du-path").value.trim() }, $("#u-status"), $("#u-scan"));
  if (job) { uJob = job; $("#du-path").value = job.result.root; await duShow(job.result.root); }
}
$("#u-scan").addEventListener("click", () => duScan());
window.exploreFolder = (path) => { location.hash = "#/disk"; duScan(path); };

function ago(ts) {
  const m = Math.round((Date.now() / 1000 - ts) / 60);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
}

async function duShow(path) {
  let d;
  try { d = await api(`/api/tree/${uJob.id}?path=${encodeURIComponent(path)}`); }
  catch (e) { setStatus($("#u-status"), e.message, true); return; }
  if (d.path !== uPath) uSel.clear();
  uPath = d.path;
  uData = d;
  d.entries.forEach((e) => { e.pct = d.size ? (e.size / d.size) * 100 : 0; e.nfiles = e.type === "dir" ? e.files : 1; });
  const r = uJob.result;
  $("#u-summary").innerHTML = stat("scanned folder", fmt(r.size)) + stat("files", r.files.toLocaleString()) +
    stat("folders", r.dirs.toLocaleString()) + stat("scanned", `${ago(d.scanned_at)} · ${r.seconds}s`);
  const rel = d.path === d.root ? [] : d.path.slice(d.root.length + 1).split("/");
  const crumbs = [{ name: d.root, path: d.root }];
  rel.forEach((part, i) => crumbs.push({ name: part, path: `${d.root}/${rel.slice(0, i + 1).join("/")}` }));
  $("#u-crumbs").innerHTML = crumbs.map((c, i) => i === crumbs.length - 1
    ? `<span>${esc(c.name)}</span>` : `<a href="#" data-path="${esc(c.path)}">${esc(c.name)}</a>`).join(" / ");
  $$("#u-crumbs a").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); duShow(a.dataset.path); }));
  $("#u-tools").hidden = false;
  duRender();
}

function duFilterActive() {
  const f = uFilt;
  return [f.sizeMin, f.sizeMax, f.pctMin, f.pctMax, f.filesMin, f.filesMax].some((x) => x != null) || !f.dirs || !f.files;
}

function duVisible() {
  const q = $("#u-search").value.trim().toLowerCase();
  const f = uFilt;
  const rows = uData.entries.filter((e) =>
    (!q || e.name.toLowerCase().includes(q)) &&
    (e.type === "dir" ? f.dirs : f.files) &&
    (f.sizeMin == null || e.size >= f.sizeMin) && (f.sizeMax == null || e.size <= f.sizeMax) &&
    (f.pctMin == null || e.pct >= f.pctMin) && (f.pctMax == null || e.pct <= f.pctMax) &&
    (f.filesMin == null || e.nfiles >= f.filesMin) && (f.filesMax == null || e.nfiles <= f.filesMax));
  const k = uSort.key, dir = uSort.dir === "asc" ? 1 : -1;
  const val = (e) => (k === "name" ? e.name.toLowerCase() : k === "files" ? e.nfiles : k === "pct" ? e.pct : e.size);
  rows.sort((a, b) => (val(a) < val(b) ? -1 : val(a) > val(b) ? 1 : 0) * dir || a.name.localeCompare(b.name));
  return rows;
}

function duChips() {
  const f = uFilt, chips = [];
  const range = (lo, hi, show) => lo != null && hi != null ? `${show(lo)}–${show(hi)}` : lo != null ? `≥ ${show(lo)}` : `≤ ${show(hi)}`;
  if (f.sizeMin != null || f.sizeMax != null) chips.push(["size", `Size ${range(f.sizeMin, f.sizeMax, fmt)}`]);
  if (f.pctMin != null || f.pctMax != null) chips.push(["pct", `% ${range(f.pctMin, f.pctMax, (x) => x + "%")}`]);
  if (f.filesMin != null || f.filesMax != null) chips.push(["files", `Files ${range(f.filesMin, f.filesMax, (x) => x.toLocaleString())}`]);
  if (!f.dirs || !f.files) chips.push(["name", f.dirs ? "Folders only" : f.files ? "Files only" : "Nothing (folders and files both hidden)"]);
  $("#u-chips").innerHTML = chips.map(([k, t]) => `<span class="chip">${esc(t)}<button data-k="${k}" title="Remove filter">✕</button></span>`).join("") +
    (chips.length ? ` <button class="link" id="u-clear">Clear all filters</button>` : "");
  $$("#u-chips .chip button").forEach((b) => b.addEventListener("click", () => { duClearFilter(b.dataset.k); duRender(); }));
  if ($("#u-clear")) $("#u-clear").addEventListener("click", () => { ["size", "pct", "files", "name"].forEach(duClearFilter); $("#u-search").value = ""; duRender(); });
}
function duClearFilter(k) {
  if (k === "size") uFilt.sizeMin = uFilt.sizeMax = null;
  if (k === "pct") uFilt.pctMin = uFilt.pctMax = null;
  if (k === "files") uFilt.filesMin = uFilt.filesMax = null;
  if (k === "name") uFilt.dirs = uFilt.files = true;
}

function duRender() {
  if (!uData) return;
  const d = uData;
  const rows = duVisible();
  const shown = new Set(rows.map((e) => e.path));
  [...uSel].forEach((p) => { if (!shown.has(p)) uSel.delete(p); });   // never act on hidden rows
  const max = Math.max(1, ...d.entries.map((e) => e.size));
  const head = (k) => {
    const c = DU_COLS[k], on = uSort.key === k;
    const filtered = (k === "size" && (uFilt.sizeMin != null || uFilt.sizeMax != null)) || (k === "pct" && (uFilt.pctMin != null || uFilt.pctMax != null)) ||
      (k === "files" && (uFilt.filesMin != null || uFilt.filesMax != null)) || (k === "name" && (!uFilt.dirs || !uFilt.files));
    return `<th class="${c.num ? "num " : ""}sortable${on ? " sorted" : ""}${filtered ? " filtered" : ""}" data-k="${k}">
      <span class="th-wrap"><button class="th-sort" data-k="${k}" title="Sort by ${c.label}">${c.label}${on ? (uSort.dir === "asc" ? " ▲" : " ▼") : ""}</button><button class="th-menu" data-k="${k}" title="Sort and filter">▾</button></span></th>`;
  };
  const deletable = rows.filter((e) => e.deletable);
  const allSel = deletable.length > 0 && deletable.every((e) => uSel.has(e.path));
  const body = rows.map((e) => {
    const icon = e.type === "dir" ? "📁" : "📄";
    const name = e.type === "dir"
      ? `<a href="#" class="u-open" data-path="${esc(e.path)}">${esc(e.name)}</a>${e.error ? ` <span class="badge bad" title="Couldn't read this folder">unreadable</span>` : ""}`
      : `${esc(e.name)}${e.hardlinked ? ` <span class="badge link" title="Hardlinked — counted once">hardlinked</span>` : ""}`;
    return `<tr class="${uSel.has(e.path) ? "selected" : ""}">
      <td>${e.deletable ? `<input type="checkbox" class="u-sel" data-path="${esc(e.path)}" ${uSel.has(e.path) ? "checked" : ""}>`
        : `<span class="muted small" title="${esc(e.protected_reason || "Protected folder")}">—</span>`}</td>
      <td class="num">${fmt(e.size)}</td>
      <td class="bar-cell"><div class="bar"><span style="width:${Math.max(0.5, (e.size / max) * 100).toFixed(1)}%"></span></div></td>
      <td class="num muted">${e.pct.toFixed(1)}%</td>
      <td class="name">${icon} ${name}</td>
      <td class="num muted">${e.type === "dir" ? e.files.toLocaleString() : ""}</td></tr>`;
  }).join("");
  const filtersOn = duFilterActive() || $("#u-search").value.trim();
  $("#u-results").innerHTML = `<table class="sticky-head du"><thead><tr>
      <th style="width:32px"><input type="checkbox" id="u-all" title="Select all shown" ${allSel ? "checked" : ""} ${deletable.length ? "" : "disabled"}></th>
      ${head("size")}<th></th>${head("pct")}${head("name")}${head("files")}</tr></thead><tbody>
    ${d.parent ? `<tr><td></td><td></td><td></td><td></td><td class="name"><a href="#" class="u-open" data-path="${esc(d.parent)}">⬑ ..</a></td><td></td></tr>` : ""}
    ${body || `<tr><td colspan="6" class="muted">${d.entries.length ? "Nothing matches the search/filters." : "Empty folder."}</td></tr>`}</tbody></table>
    <p class="muted small">${filtersOn ? `Showing ${rows.length} of ${d.entries.length}.` : ""}
      ${d.truncated ? `${d.truncated} smaller items not listed.` : ""}
      ${d.files_not_listed > 0 ? `${d.files_not_listed.toLocaleString()} smaller files in this folder aren't listed individually (they're in the totals).` : ""}</p>`;
  $$(".u-open").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); duShow(a.dataset.path); }));
  $$(".u-sel").forEach((c) => c.addEventListener("change", () => {
    if (c.checked) uSel.add(c.dataset.path); else uSel.delete(c.dataset.path);
    duRender();
  }));
  $("#u-all").addEventListener("change", (e) => { duSetAll(e.target.checked); });
  if ($("#u-all")) $("#u-all").indeterminate = !allSel && deletable.some((e) => uSel.has(e.path));
  $$(".th-sort").forEach((b) => b.addEventListener("click", () => {
    const k = b.dataset.k;
    if (uSort.key === k) uSort.dir = uSort.dir === "asc" ? "desc" : "asc";
    else { uSort.key = k; uSort.dir = k === "name" ? "asc" : "desc"; }
    duRender();
  }));
  $$(".th-menu").forEach((b) => b.addEventListener("click", (e) => { e.stopPropagation(); duMenu(b.dataset.k, b); }));
  duChips();
  const sel = d.entries.filter((e) => uSel.has(e.path));
  $("#u-actions").hidden = !d.entries.some((e) => e.deletable);
  $("#u-selinfo").textContent = `${sel.length} selected · ${fmt(sel.reduce((a, e) => a + e.size, 0))}`;
  $("#u-delete").disabled = !sel.length;
}

function duSetAll(on) {
  duVisible().filter((e) => e.deletable).forEach((e) => (on ? uSel.add(e.path) : uSel.delete(e.path)));
  duRender();
}
$("#u-selall").addEventListener("click", () => duSetAll(true));
$("#u-selnone").addEventListener("click", () => { uSel.clear(); duRender(); });
$("#u-search").addEventListener("input", () => duRender());

// ---------- column menu: sort ascending/descending + that column's filter
function unitPick(bytes) { return bytes == null ? ["", "GB"] : bytes >= UNITS.TB ? [+(bytes / UNITS.TB).toFixed(3), "TB"] : bytes >= UNITS.GB ? [+(bytes / UNITS.GB).toFixed(3), "GB"] : [+(bytes / UNITS.MB).toFixed(1), "MB"]; }
function duMenu(k, anchor) {
  const m = $("#u-menu");
  if (!m.hidden && m.dataset.k === k) { m.hidden = true; return; }
  const asc = k === "name" ? "A → Z" : k === "size" ? "Smallest first" : k === "files" ? "Fewest first" : "Lowest first";
  const desc = k === "name" ? "Z → A" : k === "size" ? "Largest first" : k === "files" ? "Most first" : "Highest first";
  let filter = "";
  if (k === "size") {
    const [lo, lu] = unitPick(uFilt.sizeMin), [hi, hu] = unitPick(uFilt.sizeMax);
    const units = (sel) => Object.keys(UNITS).map((u) => `<option ${u === sel ? "selected" : ""}>${u}</option>`).join("");
    filter = `<div class="m-row"><label>At least</label><input type="number" min="0" step="any" id="m-lo" value="${lo}"><select id="m-lou">${units(lu)}</select></div>
      <div class="m-row"><label>At most</label><input type="number" min="0" step="any" id="m-hi" value="${hi}"><select id="m-hiu">${units(hu)}</select></div>`;
  } else if (k === "pct" || k === "files") {
    const lo = k === "pct" ? uFilt.pctMin : uFilt.filesMin, hi = k === "pct" ? uFilt.pctMax : uFilt.filesMax;
    const unit = k === "pct" ? "%" : "files";
    filter = `<div class="m-row"><label>At least</label><input type="number" min="0" step="any" id="m-lo" value="${lo ?? ""}"><span class="muted">${unit}</span></div>
      <div class="m-row"><label>At most</label><input type="number" min="0" step="any" id="m-hi" value="${hi ?? ""}"><span class="muted">${unit}</span></div>
      ${k === "files" ? `<div class="muted small">A file counts as 1.</div>` : ""}`;
  } else {
    filter = `<label class="m-check"><input type="checkbox" id="m-dirs" ${uFilt.dirs ? "checked" : ""}> Folders</label>
      <label class="m-check"><input type="checkbox" id="m-files" ${uFilt.files ? "checked" : ""}> Files</label>
      <div class="muted small">Search names with the box above the table.</div>`;
  }
  m.innerHTML = `<button class="m-item" data-dir="asc">${uSort.key === k && uSort.dir === "asc" ? "✓ " : ""}Sort ${asc}</button>
    <button class="m-item" data-dir="desc">${uSort.key === k && uSort.dir === "desc" ? "✓ " : ""}Sort ${desc}</button>
    <div class="m-sep"></div><div class="m-title">Filter ${DU_COLS[k].label}</div>${filter}
    <div class="m-actions"><button class="small-btn" id="m-clear">Clear</button><button class="primary small-btn" id="m-apply">Apply</button></div>`;
  m.dataset.k = k;
  m.hidden = false;
  const r = anchor.getBoundingClientRect();
  m.style.top = `${r.bottom + window.scrollY + 4}px`;
  m.style.left = `${Math.max(8, Math.min(r.left + window.scrollX - 120, window.innerWidth - 300))}px`;
  $$(".m-item", m).forEach((b) => b.addEventListener("click", () => { uSort.key = k; uSort.dir = b.dataset.dir; m.hidden = true; duRender(); }));
  const num = (id) => { const v = $(id, m) && $(id, m).value.trim(); return v === "" || v == null ? null : Number(v); };
  $("#m-apply", m).addEventListener("click", () => {
    if (k === "size") {
      const lo = num("#m-lo"), hi = num("#m-hi");
      uFilt.sizeMin = lo == null ? null : lo * UNITS[$("#m-lou", m).value];
      uFilt.sizeMax = hi == null ? null : hi * UNITS[$("#m-hiu", m).value];
    } else if (k === "pct") { uFilt.pctMin = num("#m-lo"); uFilt.pctMax = num("#m-hi"); }
    else if (k === "files") { uFilt.filesMin = num("#m-lo"); uFilt.filesMax = num("#m-hi"); }
    else { uFilt.dirs = $("#m-dirs", m).checked; uFilt.files = $("#m-files", m).checked; }
    m.hidden = true; duRender();
  });
  $("#m-clear", m).addEventListener("click", () => { duClearFilter(k); m.hidden = true; duRender(); });
  m.onkeydown = (e) => { if (e.key === "Enter") $("#m-apply", m).click(); if (e.key === "Escape") m.hidden = true; };
}
document.addEventListener("click", (e) => {
  const m = $("#u-menu");
  if (!m.hidden && !m.contains(e.target) && !e.target.closest(".th-menu")) m.hidden = true;
});

// ---------- delete: exact list, sizes, and an explicit "this is permanent" confirmation
$("#u-delete").addEventListener("click", async () => {
  const items = uData.entries.filter((e) => uSel.has(e.path));
  if (!items.length) return;
  const trash = (INFO.trash_dir || "").replace(/\/$/, "");
  const inTrash = (p) => trash && (p === trash || p.startsWith(trash + "/"));
  const permanent = items.filter((e) => !trash || inTrash(e.path));
  const moved = items.filter((e) => trash && !inTrash(e.path));
  const total = items.reduce((a, e) => a + e.size, 0);
  const list = `<table class="confirm-list"><thead><tr><th>Item</th><th class="num">Size</th><th>What happens</th></tr></thead><tbody>
    ${items.map((e) => `<tr><td class="name">${e.type === "dir" ? "📁" : "📄"} <code>${esc(e.path)}</code>${e.type === "dir" ? ` <span class="muted small">(${e.files.toLocaleString()} files)</span>` : ""}</td>
      <td class="num">${fmt(e.size)}</td><td>${permanent.includes(e) ? `<b class="err-text">Permanently deleted</b>` : "Moved to trash"}</td></tr>`).join("")}
    </tbody><tfoot><tr><td><b>${items.length} item${items.length === 1 ? "" : "s"}</b></td><td class="num"><b>${fmt(total)}</b></td><td></td></tr></tfoot></table>`;
  const promise = confirmDialog(`Delete ${items.length} item${items.length === 1 ? "" : "s"} (${fmt(total)})?`,
    `${list}
     ${moved.length ? `<p>${moved.length} item${moved.length === 1 ? "" : "s"} will be moved to <code>${esc(trash)}</code>, where you can still recover them.</p>` : ""}
     ${permanent.length ? `<div class="warn"><b>${permanent.length} item${permanent.length === 1 ? "" : "s"} (${fmt(permanent.reduce((a, e) => a + e.size, 0))}) will be permanently deleted.</b>
       This can't be undone.${!trash ? " Turn on the trash folder in Settings › Cleanup rules to move files instead." : ""}</div>
       <label><input type="checkbox" id="o-perm"> I understand ${permanent.length === 1 ? "this item" : `these ${permanent.length} items`} will be permanently deleted and can't be recovered</label>` : ""}
     <p class="muted small">If Sonarr or Radarr manages any of these, Large shows/movies keeps them in sync instead.</p>`,
    permanent.length ? "Delete permanently" : "Move to trash");
  if (permanent.length) {
    const ok = $("#dlg-ok");
    ok.disabled = true;
    $("#o-perm").addEventListener("change", (e) => (ok.disabled = !e.target.checked));
  }
  const body = await promise;
  if (!body) return;
  try {
    const r = await api("/api/tree/delete-many", { method: "POST", body: { job_id: uJob.id, paths: items.map((e) => e.path) } });
    const failed = r.results.filter((x) => !x.ok);
    const j = await api(`/api/jobs/${uJob.id}`);
    uJob.result = j.result;
    uSel.clear();
    setStatus($("#u-status"), `Removed ${r.results.length - failed.length} of ${items.length} (${fmt(r.freed)})` +
      (failed.length ? ` — failed: ${failed.map((x) => `${baseName(x.path)}: ${x.detail}`).join("; ")}` : ""), failed.length > 0);
  } catch (e) { setStatus($("#u-status"), e.message, true); }
  duShow(uPath);
});

// ================================================================= PLEX DATABASE
let pJob = null;

async function pLoadContainers() {
  const sel = $("#p-container"), st = $("#p-cstatus");
  setStatus(st, "");
  try {
    const r = await api("/api/plex/containers");
    sel.innerHTML = `<option value="">Choose…</option>` + r.containers.map((c) =>
      `<option value="${esc(c.name)}">${esc(c.name)} (${esc(c.image)}, ${esc(c.state)})</option>`).join("");
    if (r.selected && !r.containers.some((c) => c.name === r.selected)) {
      sel.insertAdjacentHTML("beforeend", `<option value="${esc(r.selected)}">${esc(r.selected)} (not found)</option>`);
    }
    sel.value = r.selected || "";
  } catch (e) {
    sel.innerHTML = `<option value="">Docker not available</option>`;
    setStatus(st, e.message, true);
  }
  pButtons();
}

function pButtons() {
  const busy = pJob && pJob.status === "running";
  $("#p-check").disabled = $("#p-repair").disabled = $("#p-bload").disabled = busy || !$("#p-container").value;
  $$("#p-backups button").forEach((b) => (b.disabled = busy));
  $("#p-container").disabled = busy;
}

const P_OUTCOME = {
  healthy: ["Databases OK", "ok"], damaged: ["Damage found", "bad"],
  repaired: ["Repaired", "ok"], restored: ["Restored", "ok"], failed: ["Failed", "bad"],
};

function pRender() {
  const j = pJob, logEl = $("#p-log"), sum = $("#p-summary");
  if (!j) { logEl.hidden = true; sum.innerHTML = ""; return; }
  const r = j.result || {};
  logEl.hidden = !r.log;
  const atEnd = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 20;
  logEl.textContent = r.log || "";
  if (atEnd) logEl.scrollTop = logEl.scrollHeight;
  const parts = [];
  if (j.status === "running") parts.push(`<div class="stat"><b>Running</b><span>${esc(j.progress)}</span></div>`);
  else if (j.status === "error") parts.push(`<div class="stat bad"><b>Failed</b><span>${esc(j.error)}</span></div>`);
  else if (r.outcome) {
    const [label, cls] = P_OUTCOME[r.outcome] || [r.outcome, ""];
    parts.push(`<div class="stat ${cls}"><b>${esc(label)}</b><span>${esc(r.mode)} · ${new Date(j.finished * 1000).toLocaleString()}</span></div>`);
  }
  for (const [db, v] of Object.entries(r.checks || {})) {
    if (r.mode === "restore") continue;   // these are the backup's checks, shown in the log
    const repaired = (r.repaired || []).includes(db);
    parts.push(`<div class="stat ${v === "ok" || repaired ? "ok" : "bad"}"><b>${repaired ? "repaired" : esc(v)}</b><span>${esc(db)}</span></div>`);
  }
  for (const db of r.restored || []) parts.push(`<div class="stat ok"><b>restored</b><span>${esc(db)} from ${esc(r.restore_from?.id)}</span></div>`);
  if (r.backup_host) parts.push(`<div class="stat"><b>Backup</b><span><code>${esc(r.backup_host)}</code></span></div>`);
  if (r.restarted === false) parts.push(`<div class="stat bad"><b>Plex not restarted</b><span>Start it from the Unraid Docker tab</span></div>`);
  sum.innerHTML = parts.join("");
  if (j.status !== "running" && r.outcome === "damaged") {
    setStatus($("#p-status"), "Damage found. Run Repair to fix it.", true);
  }
}

async function pPoll(jobId) {
  for (;;) {
    pJob = await api(`/api/jobs/${jobId}`);
    pRender(); pButtons();
    if (pJob.status !== "running") return;
    await new Promise((r) => setTimeout(r, 1000));
  }
}

async function pStart(mode, body) {
  const st = $("#p-status");
  setStatus(st, "");
  try {
    const { job_id } = await api(`/api/plex/${mode}`, { method: "POST", body });
    pJob = { id: job_id, status: "running", progress: "starting…", result: null };
    pButtons();
    await pPoll(job_id);
  } catch (e) { setStatus(st, e.message, true); }
  pButtons();
}

let pBackups = [];
async function pLoadBackups() {
  const st = $("#p-bstatus"), out = $("#p-backups");
  setStatus(st, "Looking…");
  $("#p-bload").disabled = true;
  try {
    const r = await api("/api/plex/backups");
    pBackups = r.backups;
    setStatus(st, r.backups.length ? `${r.backups.length} backup(s) in ${r.folder}` : `No backups found in ${r.folder}`);
    out.innerHTML = !r.backups.length ? "" : `<table><thead><tr><th>Made</th><th>By</th><th>Name</th>
      <th class="num">Size</th><th></th></tr></thead><tbody>${r.backups.map((b, i) => `<tr>
        <td>${new Date(b.mtime * 1000).toLocaleString()}</td><td>${esc(b.source)}</td><td><code>${esc(b.id)}</code></td>
        <td class="num">${fmt(b.size)}</td>
        <td class="num"><button class="danger" data-i="${i}">Restore…</button></td></tr>`).join("")}</tbody></table>`;
  } catch (e) { setStatus(st, e.message, true); out.innerHTML = ""; }
  pButtons();
}
$("#p-bload").addEventListener("click", pLoadBackups);
$("#p-backups").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-i]");
  if (!btn) return;
  const b = pBackups[+btn.dataset.i], c = esc($("#p-container").value);
  if (!await confirmDialog("Restore this backup?",
    `<p>Restore the Plex database from ${b.source === "Plex" ? "Plex's" : "the app's"} backup
      <b><code>${esc(b.id)}</code></b> (${new Date(b.mtime * 1000).toLocaleString()})?</p>
     <p><b>${c}</b> will be stopped and the current database backed up first. The backup is only swapped in if it
      passes the integrity check. Anything added to Plex since then (new media, watch history) is lost; Plex
      picks up new files on its next library scan.</p>`, "Stop Plex and restore")) return;
  await pStart("restore", { kind: b.kind, id: b.id });
  pLoadBackups();
});

$("#p-container").addEventListener("change", async (e) => {
  try {
    await api("/api/plex/container", { method: "PUT", body: { name: e.target.value } });
    setStatus($("#p-cstatus"), e.target.value ? "Saved ✔" : "");
  } catch (err) { setStatus($("#p-cstatus"), err.message, true); }
  pButtons();
});
$("#p-refresh").addEventListener("click", pLoadContainers);
$("#p-check").addEventListener("click", async () => {
  const c = esc($("#p-container").value);
  if (await confirmDialog("Check the Plex database?",
    `<p><b>${c}</b> will be stopped, its database backed up and checked, then started again.
      Anyone watching will be interrupted.</p>`, "Stop Plex and check", false)) pStart("check");
});
$("#p-repair").addEventListener("click", async () => {
  const c = esc($("#p-container").value);
  if (await confirmDialog("Repair the Plex database?",
    `<p><b>${c}</b> will be stopped and its database backed up, checked and rebuilt. The rebuilt copy only replaces
      the original if it passes the integrity check. Plex is started again afterwards.</p>
     <p>This can take several minutes on a large library. Anyone watching will be interrupted.</p>`,
    "Stop Plex and repair")) pStart("repair");
});

// ================================================================= SETTINGS (shared)
async function loadSettings() {
  SETTINGS = await api("/api/settings");
  $("#t-age").value = SETTINGS.torrent_max_age_days;
  $("#l-min").value = SETTINGS.large_folder_min_gb;
  renderTorrentFolders();
  if (window.settingsLoaded) window.settingsLoaded(SETTINGS);
}
$("#du-browse").addEventListener("click", async () => {
  const p = await window.pickFolder($("#du-path").value);
  if (p) $("#du-path").value = p;
});

// ================================================================= LOGIN
$("#logout").addEventListener("click", async () => {
  await fetch("/api/auth/logout", { method: "POST" });
  location.href = "/login";
});
$("#pw-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const st = $("#pw-status");
  if ($("#pw-new").value !== $("#pw-confirm").value) return setStatus(st, "New passwords don't match", true);
  try {
    await api("/api/auth/change", { method: "POST", body: {
      current_password: $("#pw-current").value, new_username: $("#pw-user").value.trim(), new_password: $("#pw-new").value } });
    ["#pw-current", "#pw-new", "#pw-confirm"].forEach((s) => ($(s).value = ""));
    setStatus(st, "Login updated ✔ — other devices have been signed out");
    loadInfo();
  } catch (err) { setStatus(st, err.message, true); }
});

async function loadInfo() {
  INFO = await api("/api/info");
  const me = await api("/api/auth/state");
  $("#whoami").textContent = me.user || "";
  if (!$("#pw-user").value) $("#pw-user").value = me.user || "";
  if (!uJob) $("#du-path").value = INFO.disk_usage_path;
  const b = $("#trash-banner");
  b.hidden = false;
  b.innerHTML = INFO.trash_dir ? `🗑 Deletes move files to <code>${esc(INFO.trash_dir)}</code>`
    : `⚠ Deletes are permanent — <a href="#/settings/cleanup">turn on the trash folder</a> to move files instead`;
}

// Restore the last finished scan of each kind (e.g. after a page reload)
async function restore() {
  for (const [kind, set] of [["torrents", (j) => { tJob = j; renderTorrents(); }],
                             ["large", (j) => { lJob = j; renderLarge(); }]]) {
    const j = await api(`/api/jobs/latest/${kind}`).catch(() => null);
    if (j && j.status === "done") set(j);
  }
  for (const kind of ["dupes_tv", "dupes_movies"]) {
    const j = await api(`/api/jobs/latest/${kind}`).catch(() => null);
    if (j && j.status === "done" && (!dJob || j.started > dJob.started)) dJob = j;
  }
  const tj = await api("/api/jobs/latest/tree").catch(() => null);
  if (tj && tj.status === "done") { uJob = tj; $("#du-path").value = tj.result.root; duShow(tj.result.root); }
  const pj = await api("/api/jobs/latest/plex").catch(() => null);
  if (pj) { pJob = pj; pRender(); if (pj.status === "running") pPoll(pj.id); }
  pLoadContainers();
  if (dJob) { $("#d-media").value = dJob.kind; $("#d-cross").checked = !!dJob.params.cross_library; renderDupes(); }
}

route();
loadSettings().then(loadInfo).then(restore).catch((e) => alert(`Failed to load: ${e.message}`));
