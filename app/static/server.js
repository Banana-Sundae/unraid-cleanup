"use strict";
/* Server tools: health, app databases, cache and mover, alerts. All read-only.
   Relies on $, $$, esc, fmt, api, setStatus, stat, runScan, pollJob, toast, INFO from app.js/settings.js. */

const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : "never");
const pctBar = (pct, warnAt = 80, badAt = 92) =>
  `<span class="bar"><i class="${pct >= badAt ? "bad" : pct >= warnAt ? "warn" : ""}" style="width:${Math.min(100, pct)}%"></i></span>${pct.toFixed(0)}%`;
const levelBadge = (lvl) => `<span class="badge ${lvl === "critical" ? "bad" : "orphan"}">${esc(lvl)}</span>`;

function missingMounts(av, which) {
  const lines = [];
  if (which.includes("emhttp") && !av.emhttp)
    lines.push("Unraid's status files aren't mounted. Add the <b>Unraid status</b> path to the container " +
      "(host <code>/var/local/emhttp</code> to <code>/host/emhttp</code>, read-only).");
  if (which.includes("mnt") && !av.mnt)
    lines.push("Unraid's <code>/mnt</code> isn't mounted. Add the <b>Unraid /mnt</b> path to the container " +
      "(host <code>/mnt</code> to <code>/host/mnt</code>, read-only).");
  return lines.map((l) => `<div class="warn">${l}</div>`).join("");
}

// ================================================================= SERVER HEALTH
async function loadHealth() {
  const st = $("#h-status");
  setStatus(st, "Loading…");
  let h;
  try { h = await api("/api/server/health"); } catch (e) { return setStatus(st, e.message, true); }
  setStatus(st, `Updated ${new Date().toLocaleTimeString()}`);
  $("#h-missing").innerHTML = missingMounts(h.available, ["emhttp", "mnt"]);
  const a = h.array;
  const disks = h.disks || [];
  const hot = disks.filter((d) => d.temp_c != null).map((d) => d.temp_c);
  const errs = disks.reduce((n, d) => n + (d.errors || 0), 0);
  $("#h-summary").innerHTML = a ? [
    `<div class="stat ${a.state === "STARTED" ? "okv" : "bad"}"><b>${esc(a.state.toLowerCase())}</b><span>array</span></div>`,
    `<div class="stat ${a.disabled + a.invalid + a.missing ? "bad" : ""}"><b>${a.disabled + a.invalid + a.missing}</b><span>disabled / missing disks</span></div>`,
    `<div class="stat ${errs ? "bad" : ""}"><b>${errs}</b><span>disk errors</span></div>`,
    stat("hottest disk", hot.length ? `${Math.max(...hot)} °C` : "—"),
    stat(a.parity_running ? `parity ${a.parity_action || "check"} running` : "last parity check",
      a.parity_running ? `${a.parity_progress}%` : a.parity_last ? `${new Date(a.parity_last * 1000).toLocaleDateString()} · ${a.parity_last_errors ?? "?"} errors` : "—"),
    a.version ? stat("Unraid", esc(a.version)) : "",
  ].join("") : "";
  const act = Object.values(h.alerts || {});
  $("#h-alerts").innerHTML = act.length
    ? `<div class="warn">${act.length} active alert${act.length === 1 ? "" : "s"}: ${act.map((x) => esc(x.title)).join(" · ")} — <a href="#/alerts">see Alerts</a></div>` : "";

  $("#h-disks").innerHTML = disks.length ? `<table><thead><tr><th>Disk</th><th>Type</th><th>Status</th>
      <th class="num">Temp</th><th class="num">Errors</th><th class="num">Size</th><th>Used</th><th class="num">Free</th><th>FS</th></tr></thead><tbody>
    ${disks.map((d) => {
      const used = d.fs_size && d.fs_free != null ? 100 * (d.fs_size - d.fs_free) / d.fs_size : null;
      return `<tr><td class="name">${esc(d.name)} <span class="muted small">${esc(d.id)}</span></td><td>${esc(d.type)}</td>
        <td>${d.ok ? `<span class="badge best">ok</span>` : `<span class="badge bad">${esc(d.status)}</span>`}
          ${d.spun_down ? `<span class="badge">spun down</span>` : ""}</td>
        <td class="num">${d.temp_c != null ? `${d.temp_c} °C` : "—"}</td>
        <td class="num ${d.errors ? "err-text" : ""}">${d.errors}</td>
        <td class="num">${fmt(d.size)}</td><td>${used != null ? pctBar(used) : "—"}</td>
        <td class="num">${d.fs_free != null ? fmt(d.fs_free) : "—"}</td><td>${esc(d.fs_type)}</td></tr>`;
    }).join("")}</tbody></table>` : `<p class="muted">No disk information.</p>`;

  $("#h-pools").innerHTML = h.pools.length ? `<table><thead><tr><th>Pool</th><th class="num">Size</th><th>Used</th>
      <th class="num">Free</th><th></th></tr></thead><tbody>
    ${h.pools.map((p) => `<tr><td>${esc(p.name)}</td><td class="num">${fmt(p.size)}</td><td>${pctBar(p.used_pct)}</td>
      <td class="num">${fmt(p.free)}</td><td><a href="#/cache" data-pool="${esc(p.name)}" class="small pool-link">What's on it?</a></td></tr>`).join("")}
    </tbody></table>` : `<p class="muted">No pools found.</p>`;
  $$(".pool-link").forEach((l) => l.addEventListener("click", () => { cachePoolWanted = l.dataset.pool; }));
}
$("#h-refresh").addEventListener("click", loadHealth);

// ================================================================= APP DATABASES
let dbJob = null;
const dbOpen = new Set();

function renderDatabases() {
  const r = dbJob.result;
  $("#db-root").textContent = r.root;
  $("#db-summary").innerHTML = stat("databases", r.databases.length) + stat("total size", fmt(r.total)) +
    `<div class="stat ${r.problems ? "bad" : ""}"><b>${r.problems}</b><span>failed integrity checks</span></div>` +
    stat("biggest app", r.apps.length ? `${esc(r.apps[0].app)} · ${fmt(r.apps[0].size)}` : "—");
  if (!r.databases.length) { $("#db-results").innerHTML = `<p class="muted">No SQLite databases found.</p>`; return; }
  $("#db-results").innerHTML = `<table class="sticky-head"><thead><tr><th>Database</th><th class="num">Size</th>
      <th class="num">Last 7 days</th><th class="num">Free inside</th><th>Integrity</th><th></th></tr></thead><tbody>
    ${r.databases.map((d) => {
      const g = d.growth_7d;
      const integ = d.error ? `<span class="badge bad" title="${esc(d.error)}">can't open</span>`
        : d.integrity ? (d.integrity.ok ? `<span class="badge best">${d.integrity.kind} ok</span>`
          : `<span class="badge bad">${esc(d.integrity.messages.length)} problem(s)</span>`)
        : d.integrity_skipped ? `<span class="badge">not checked (big)</span>` : "—";
      const open = dbOpen.has(d.id);
      return `<tr class="clickable db-row" data-id="${d.id}"><td class="name">${open ? "▾" : "▸"} <b>${esc(d.app)}</b>
          <span class="muted">${esc(d.rel.slice(d.app.length))}</span>
          ${d.snapshot ? `<span class="badge" title="Read as a snapshot because the mount is read-only and the database uses WAL; figures may lag while the app writes">snapshot</span>` : ""}
          ${d.hints.length ? `<span class="badge orphan">${d.hints.length} tip${d.hints.length === 1 ? "" : "s"}</span>` : ""}</td>
        <td class="num">${fmt(d.size + d.wal_size)}</td>
        <td class="num">${g ? `${g.bytes >= 0 ? "+" : "−"}${fmt(Math.abs(g.bytes))}` : "—"}</td>
        <td class="num">${d.free_bytes != null ? fmt(d.free_bytes) : "—"}</td><td>${integ}</td>
        <td><button class="small-btn db-check" data-id="${d.id}">Full check</button></td></tr>
      ${open ? `<tr class="sub"><td colspan="6">
        <div class="muted small">${esc(d.path)} · modified ${when(d.mtime)}${d.wal_size ? ` · WAL ${fmt(d.wal_size)}` : ""}${d.journal_mode ? ` · journal ${esc(d.journal_mode)}` : ""}${g ? ` · growth measured over ${g.days} days` : ""}</div>
        ${d.tables.length ? `<div class="small">Biggest tables: ${d.tables.map((t) => `<code>${esc(t.name)}</code> ${t.size != null ? fmt(t.size) : `${t.rows.toLocaleString()} rows`}`).join(" · ")}</div>` : ""}
        ${d.integrity && !d.integrity.ok ? `<div class="err-text small">${d.integrity.messages.map(esc).join("<br>")}</div>` : ""}
        ${d.hints.length ? `<ul class="hintlist">${d.hints.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
      </td></tr>` : ""}`;
    }).join("")}</tbody></table>`;
  $$(".db-row").forEach((row) => row.addEventListener("click", (e) => {
    if (e.target.closest("button")) return;
    const id = row.dataset.id;
    dbOpen.has(id) ? dbOpen.delete(id) : dbOpen.add(id);
    renderDatabases();
  }));
  $$(".db-check").forEach((b) => b.addEventListener("click", () => dbFullCheck(b.dataset.id, b)));
}

async function dbFullCheck(id, button) {
  const st = $("#db-status");
  button.disabled = true;
  try {
    const { job_id } = await api("/api/db/check", { method: "POST", body: { job_id: dbJob.id, id } });
    const j = await pollJob(job_id, st);
    const d = dbJob.result.databases.find((x) => x.id === id);
    Object.assign(d, { integrity: j.result.integrity, error: j.result.error, snapshot: j.result.snapshot, integrity_skipped: false });
    const fresh = await api(`/api/jobs/${dbJob.id}`);
    dbJob.result = fresh.result;
    dbOpen.add(id);
    setStatus(st, `${d.rel}: ${j.result.error ? j.result.error : j.result.integrity.ok ? "integrity check ok" : "integrity problems found"}`,
      !!j.result.error || !j.result.integrity.ok);
  } catch (e) { setStatus(st, e.message, true); }
  button.disabled = false;
  renderDatabases();
}

$("#db-scan").addEventListener("click", async () => {
  const j = await runScan("databases", {}, $("#db-status"), $("#db-scan"));
  if (j) { dbJob = j; renderDatabases(); }
});

// ================================================================= CACHE AND MOVER
let cJob = null, cachePoolWanted = null;
const cOpen = new Set();
const MOVER_BADGE = {
  moves: `<span class="badge tracked">moves</span>`, stays: `<span class="badge best">stays</span>`,
  stray: `<span class="badge orphan">won't move</span>`, unknown: `<span class="badge">unknown</span>`,
};

async function loadPools() {
  const pools = await api("/api/server/pools").catch(() => []);
  const sel = $("#c-pool");
  const keep = cachePoolWanted || sel.value || (cJob && cJob.result.pool) || "cache";
  sel.innerHTML = pools.map((p) => `<option value="${esc(p.name)}">${esc(p.name)} (${p.used_pct.toFixed(0)}% full)</option>`).join("");
  if (pools.some((p) => p.name === keep)) sel.value = keep;
  $("#c-scan").disabled = !pools.length;
  $("#c-missing").innerHTML = pools.length ? "" : missingMounts(INFO.host || {}, ["mnt"]) || `<p class="muted">No pools found.</p>`;
  if (cachePoolWanted && cJob && cJob.result.pool !== cachePoolWanted) cJob = null;
  cachePoolWanted = null;
}

function renderCache() {
  if (!cJob) { $("#c-summary").innerHTML = ""; $("#c-results").innerHTML = ""; return; }
  const r = cJob.result;
  const u = r.usage;
  $("#c-summary").innerHTML = (u ? stat(`${r.pool} used`, `${fmt(u.used)} of ${fmt(u.size)} (${u.used_pct.toFixed(0)}%)`) : "") +
    stat("moves on next mover run", fmt(r.will_move)) +
    stat("mover schedule", esc(r.mover_schedule) + (r.mover_active ? " · running now" : "")) +
    stat("scanned", `${when(r.scanned_at)} · ${r.seconds}s`);
  $("#c-results").innerHTML = `<table><thead><tr><th>Share</th><th class="num">Size</th><th class="num">Files</th>
      <th>Cache setting</th><th>Mover</th></tr></thead><tbody>
    ${r.shares.map((s) => {
      const open = cOpen.has(s.share);
      return `<tr class="clickable c-row" data-share="${esc(s.share)}"><td class="name">${open ? "▾" : "▸"} ${esc(s.share)}</td>
        <td class="num">${fmt(s.size)}</td><td class="num">${s.files.toLocaleString()}</td>
        <td>${esc(s.use_cache ?? "—")}</td><td>${MOVER_BADGE[s.mover] || ""} <span class="muted small">${esc(s.mover_detail)}</span></td></tr>
      ${open ? s.top.map((t) => `<tr class="sub"><td class="name" style="padding-left:32px">${t.type === "dir" ? "📁" : "📄"} ${esc(t.name)}</td>
        <td class="num">${fmt(t.size)}</td><td colspan="3"></td></tr>`).join("") : ""}`;
    }).join("")}
    ${r.loose_files_size ? `<tr><td class="muted">Files at the top of the pool</td><td class="num">${fmt(r.loose_files_size)}</td><td colspan="3"></td></tr>` : ""}
    </tbody></table>`;
  $$(".c-row").forEach((row) => row.addEventListener("click", () => {
    const s = row.dataset.share;
    cOpen.has(s) ? cOpen.delete(s) : cOpen.add(s);
    renderCache();
  }));
}

$("#c-scan").addEventListener("click", async () => {
  const j = await runScan("cache", { pool: $("#c-pool").value }, $("#c-status"), $("#c-scan"));
  if (j) { cJob = j; cOpen.clear(); renderCache(); }
});

// ================================================================= ALERTS
function renderAlerts(s) {
  const act = Object.values(s.active || {});
  $("#a-summary").innerHTML = `<div class="stat ${act.length ? "bad" : "okv"}"><b>${act.length}</b><span>active alerts</span></div>` +
    stat("last check", when(s.last_run)) +
    stat("checks run", SETTINGS.alert_interval_hours ? `every ${SETTINGS.alert_interval_hours} h` : "off") +
    stat("notifications", SETTINGS.alert_webhook_url ? esc(SETTINGS.alert_webhook_kind) : "not set up");
  $("#a-active").innerHTML = (s.errors || []).map((e) => `<div class="warn">${esc(e)}</div>`).join("") +
    (act.length ? `<table><thead><tr><th>Alert</th><th>Level</th><th>Since</th></tr></thead><tbody>
      ${act.map((a) => `<tr><td>${esc(a.title)}${a.detail ? ` <span class="muted small">${esc(a.detail)}</span>` : ""}</td>
        <td>${levelBadge(a.level)}</td><td class="small">${when(a.since)}</td></tr>`).join("")}</tbody></table>`
      : `<div class="ok-box">No active alerts.</div>`);
  const lg = (s.log || []).slice().reverse();
  $("#a-log").innerHTML = lg.length ? `<table><thead><tr><th>When</th><th>Event</th><th>Alert</th></tr></thead><tbody>
    ${lg.map((x) => `<tr><td class="small">${when(x.ts)}</td><td>${x.event === "new" ? levelBadge(x.level) : `<span class="badge best">cleared</span>`}</td>
      <td>${esc(x.title)}</td></tr>`).join("")}</tbody></table>` : `<p class="muted">Nothing yet.</p>`;
}
async function loadAlerts() {
  try { renderAlerts(await api("/api/alerts")); } catch (e) { setStatus($("#a-status"), e.message, true); }
}
$("#a-run").addEventListener("click", async () => {
  const b = $("#a-run"), st = $("#a-status");
  b.disabled = true;
  setStatus(st, "Checking…");
  try {
    const s = await api("/api/alerts/run", { method: "POST" });
    renderAlerts(s);
    setStatus(st, `Checked ${new Date().toLocaleTimeString()}: ${s.new.length} new, ${s.cleared.length} cleared`);
  } catch (e) { setStatus(st, e.message, true); }
  b.disabled = false;
});
$("#a-test").addEventListener("click", async () => {
  const st = $("#a-status");
  try { await api("/api/alerts/test", { method: "POST" }); setStatus(st, "Test notification sent ✔"); }
  catch (e) { setStatus(st, e.message, true); }
});

// ================================================================= page hooks
window.onServerPage = (page) => {
  if (page === "health") loadHealth();
  if (page === "cache") loadPools().then(renderCache);
  if (page === "alerts") loadAlerts();
  if (page === "databases" && INFO.appdata_dir && !dbJob) $("#db-root").textContent = INFO.appdata_dir;
};

(async () => {
  for (const [kind, set] of [["databases", (j) => { dbJob = j; renderDatabases(); }],
                             ["cache", (j) => { cJob = j; renderCache(); }]]) {
    const j = await api(`/api/jobs/latest/${kind}`).catch(() => null);
    if (j && j.status === "done") set(j);
  }
  window.onServerPage(currentPage);
})();
