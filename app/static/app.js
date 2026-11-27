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
  torrents: "Old torrents", dupes: "Duplicates", large: "Large shows/movies", ncdu: "Disk usage",
  "settings/libraries": "Settings › Media libraries", "settings/torrents": "Settings › Torrents",
  "settings/cleanup": "Settings › Cleanup rules", "settings/connections": "Settings › Connections",
  "settings/security": "Settings › Security", "settings/advanced": "Settings › Advanced",
};
const DRAFT_PAGES = ["settings/libraries", "settings/torrents", "settings/cleanup"];
let currentPage = null;

function route() {
  let page = location.hash.replace(/^#\/?/, "") || "torrents";
  if (page === "settings") page = "settings/libraries";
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
  document.title = `${PAGE_TITLES[page]} · Unraid Cleanup`;
  if (window.onSettingsPage) window.onSettingsPage(page);
}
window.addEventListener("hashchange", route);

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
    `<button class="small-btn l-ncdu" data-path="${esc(v.path)}" title="See what's taking the space in this folder">Explore</button>`;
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
  $$(".l-ncdu").forEach((b) => b.addEventListener("click", () => window.exploreFolder(b.dataset.path)));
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
function ncduUrl(path) {
  return path ? `/ncdu/?arg=${encodeURIComponent(path)}` : "/ncdu/";
}
$("#n-open").addEventListener("click", () => {
  const url = ncduUrl($("#n-path").value.trim());
  $("#n-frame").src = url;
  $("#n-popout").href = url;
});

function setDuMode(mode) {
  const term = mode === "term";
  $("#n-mode-term").classList.toggle("active", term);
  $("#n-mode-tree").classList.toggle("active", !term);
  $("#n-term-view").hidden = !term;
  $("#n-tree-view").hidden = term;
  localStorage.setItem("uc.duMode", mode);
}
$("#n-mode-tree").addEventListener("click", () => setDuMode("tree"));
$("#n-mode-term").addEventListener("click", () => setDuMode("term"));
setDuMode(localStorage.getItem("uc.duMode") || "tree");

let uJob = null, uPath = null;

async function duScan(path) {
  if (path) $("#n-path").value = path;
  const job = await runScan("tree", { path: $("#n-path").value.trim() }, $("#u-status"), $("#u-scan"));
  if (job) { uJob = job; $("#n-path").value = job.result.root; await duShow(job.result.root); }
}
$("#u-scan").addEventListener("click", () => duScan());
window.exploreFolder = (path) => { location.hash = "#/ncdu"; setDuMode("tree"); duScan(path); };

function ago(ts) {
  const m = Math.round((Date.now() / 1000 - ts) / 60);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
}

async function duShow(path) {
  let d;
  try { d = await api(`/api/tree/${uJob.id}?path=${encodeURIComponent(path)}`); }
  catch (e) { setStatus($("#u-status"), e.message, true); return; }
  uPath = d.path;
  const r = uJob.result;
  $("#u-summary").innerHTML = stat("scanned folder", fmt(r.size)) + stat("files", r.files.toLocaleString()) +
    stat("folders", r.dirs.toLocaleString()) + stat("scanned", `${ago(d.scanned_at)} · ${r.seconds}s`);
  // breadcrumbs from the scan root down
  const rel = d.path === d.root ? [] : d.path.slice(d.root.length + 1).split("/");
  const crumbs = [{ name: d.root, path: d.root }];
  rel.forEach((part, i) => crumbs.push({ name: part, path: `${d.root}/${rel.slice(0, i + 1).join("/")}` }));
  $("#u-crumbs").innerHTML = crumbs.map((c, i) => i === crumbs.length - 1
    ? `<span>${esc(c.name)}</span>` : `<a href="#" data-path="${esc(c.path)}">${esc(c.name)}</a>`).join(" / ");
  $$("#u-crumbs a").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); duShow(a.dataset.path); }));

  const max = d.entries.length ? d.entries[0].size || 1 : 1;
  const rows = d.entries.map((e) => {
    const pct = d.size ? (e.size / d.size) * 100 : 0;
    const icon = e.type === "dir" ? "📁" : "📄";
    const name = e.type === "dir"
      ? `<a href="#" class="u-open" data-path="${esc(e.path)}">${esc(e.name)}</a>${e.error ? ` <span class="badge bad" title="Couldn't read this folder">unreadable</span>` : ""}`
      : `${esc(e.name)}${e.hardlinked ? ` <span class="badge link" title="Hardlinked — counted once">hardlinked</span>` : ""}`;
    return `<tr>
      <td class="num">${fmt(e.size)}</td>
      <td class="bar-cell"><div class="bar"><span style="width:${Math.max(0.5, (e.size / max) * 100).toFixed(1)}%"></span></div></td>
      <td class="num muted">${pct.toFixed(1)}%</td>
      <td class="name">${icon} ${name}</td>
      <td class="num muted">${e.type === "dir" ? e.files.toLocaleString() : ""}</td>
      <td class="nowrap">${e.deletable ? `<button class="icon-btn u-del" data-path="${esc(e.path)}" data-size="${e.size}" title="Delete">🗑</button>` : ""}</td>
    </tr>`;
  }).join("");
  $("#u-results").innerHTML = `<table class="sticky-head du"><thead><tr><th class="num">Size</th><th></th><th class="num">%</th>
      <th>Name</th><th class="num">Files</th><th></th></tr></thead><tbody>
    ${d.parent ? `<tr><td></td><td></td><td></td><td class="name"><a href="#" class="u-open" data-path="${esc(d.parent)}">⬑ ..</a></td><td></td><td></td></tr>` : ""}
    ${rows || `<tr><td colspan="6" class="muted">Empty folder.</td></tr>`}</tbody></table>
    ${d.truncated ? `<p class="muted small">${d.truncated} smaller items not shown.</p>` : ""}
    ${d.files_not_listed > 0 ? `<p class="muted small">${d.files_not_listed.toLocaleString()} smaller files in this folder aren't listed individually (they're included in the totals).</p>` : ""}`;
  $$(".u-open").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); duShow(a.dataset.path); }));
  $$(".u-del").forEach((b) => b.addEventListener("click", () => duDelete(b.dataset.path, Number(b.dataset.size))));
}

async function duDelete(path, size) {
  const inTrash = INFO.trash_dir && (path === INFO.trash_dir || path.startsWith(INFO.trash_dir.replace(/\/$/, "") + "/"));
  const ok = await confirmDialog(`Delete ${baseName(path)}?`,
    `<p><code>${esc(path)}</code> — ${fmt(size)}</p>
     <p>${inTrash ? "<b>It's in the trash folder, so this deletes it permanently.</b>"
       : INFO.trash_dir ? `It will be moved to <code>${esc(INFO.trash_dir)}</code>.` : "<b>This permanently deletes it.</b>"}</p>
     <p class="muted small">If Sonarr or Radarr manages this, deleting it from Large shows/movies keeps them in sync instead.</p>`, "Delete");
  if (!ok) return;
  try {
    const r = await api("/api/tree/delete", { method: "POST", body: { job_id: uJob.id, path } });
    const j = await api(`/api/jobs/${uJob.id}`);
    uJob.result = j.result;
    setStatus($("#u-status"), `${r.detail.startsWith("moved") ? "Moved to trash" : "Deleted"}: ${baseName(path)} (${fmt(r.freed)})`);
  } catch (e) { setStatus($("#u-status"), e.message, true); }
  duShow(uPath);
}

// ================================================================= SETTINGS (shared)
async function loadSettings() {
  SETTINGS = await api("/api/settings");
  $("#t-age").value = SETTINGS.torrent_max_age_days;
  $("#l-min").value = SETTINGS.large_folder_min_gb;
  renderTorrentFolders();
  if (window.settingsLoaded) window.settingsLoaded(SETTINGS);
}
$("#n-browse").addEventListener("click", async () => {
  const p = await window.pickFolder($("#n-path").value);
  if (p) $("#n-path").value = p;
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
  $("#n-path").value = INFO.ncdu_default_path;
  $("#n-popout").href = ncduUrl($("#n-path").value);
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
  if (tj && tj.status === "done") { uJob = tj; $("#n-path").value = tj.result.root; duShow(tj.result.root); }
  if (dJob) { $("#d-media").value = dJob.kind; $("#d-cross").checked = !!dJob.params.cross_library; renderDupes(); }
}

route();
loadSettings().then(loadInfo).then(restore).catch((e) => alert(`Failed to load: ${e.message}`));
