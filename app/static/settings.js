"use strict";
/* Settings pages. Relies on $, $$, esc, fmt, api, setStatus, confirmDialog, loadInfo from app.js. */

const MASK = "••••••••";
const defaultTrash = () => `${(INFO.browse_root || "/data").replace(/\/$/, "")}/.cleanup-trash`;
let SAVED = null;   // last settings from the server (API keys masked)
let DRAFT = null;   // what the form currently shows
const clone = (o) => JSON.parse(JSON.stringify(o));
const isInstanceKey = (k) => k === "sonarr_instances" || k === "radarr_instances";

function draftOnly(cfg) {
  const out = {};
  for (const k of Object.keys(cfg || {})) if (!isInstanceKey(k)) out[k] = cfg[k];
  return out;
}

window.settingsDirty = () => !!SAVED && JSON.stringify(draftOnly(DRAFT)) !== JSON.stringify(draftOnly(SAVED));
window.settingsDiscard = () => { DRAFT = clone(SAVED); renderAll(); };
window.settingsLoaded = (cfg) => {
  const wasDirty = window.settingsDirty();
  SAVED = clone(cfg);
  if (!wasDirty || !DRAFT) DRAFT = clone(cfg);
  else for (const k of ["sonarr_instances", "radarr_instances"]) DRAFT[k] = clone(cfg[k]);
  renderAll();
  if (location.hash === "#/settings/connections" && !Object.keys(connStatus).length) testAllConnections();
};
window.onSettingsPage = (page) => {
  if (page === "settings/connections") testAllConnections();
  if (page === "settings/advanced") $("#adv-json").value = JSON.stringify(SAVED, null, 2);
};
window.addEventListener("beforeunload", (e) => { if (window.settingsDirty()) { e.preventDefault(); e.returnValue = ""; } });

function toast(msg, err = false) {
  let t = $("#toast");
  if (!t) { t = document.createElement("div"); t.id = "toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.className = err ? "show err" : "show";
  clearTimeout(t._timer);
  t._timer = setTimeout(() => (t.className = ""), err ? 7000 : 3500);
}

async function putSettings(payload) {
  const res = await api("/api/settings", { method: "PUT", body: payload });
  SETTINGS = res.settings;
  await loadSettings();          // refreshes SAVED/DRAFT through settingsLoaded
  await loadInfo();              // trash banner, disk usage start folder
  return res.warnings || [];
}

// ---------------------------------------------------------------- render
function renderAll() {
  if (!DRAFT) return;
  $$("[data-bind]").forEach((el) => { el.value = DRAFT[el.dataset.bind] ?? ""; });
  $$(".pathlist").forEach(renderPathList);
  $$(".chips").forEach(renderChips);
  const useTrash = !!DRAFT.trash_dir;
  $("#f-use-trash").checked = useTrash;
  $("#trash-field").classList.toggle("disabled", !useTrash);
  $("#f-trash_dir").disabled = !useTrash;
  if (useTrash) $("#f-trash_dir").value = DRAFT.trash_dir;
  else if (!$("#f-trash_dir").value) $("#f-trash_dir").value = defaultTrash();
  $$(".instance-grid").forEach(renderInstances);
  updateDirty();
}

function updateDirty() {
  const dirty = window.settingsDirty();
  $("#settings-save").disabled = !dirty;
  $("#settings-discard").disabled = !dirty;
  if (dirty) setStatus($("#settings-status"), "Unsaved changes");
  else if ($("#settings-status").textContent === "Unsaved changes") setStatus($("#settings-status"), "");
}

// simple fields
$$("[data-bind]").forEach((el) => el.addEventListener("input", () => {
  const v = el.value;
  DRAFT[el.dataset.bind] = el.dataset.type === "number" ? (v === "" ? null : Number(v)) : v;
  updateDirty();
}));

// trash toggle
$("#f-use-trash").addEventListener("change", (e) => {
  DRAFT.trash_dir = e.target.checked ? ($("#f-trash_dir").value.trim() || defaultTrash()) : "";
  renderAll();
});
$("#f-trash_dir").addEventListener("input", (e) => { DRAFT.trash_dir = e.target.value; updateDirty(); });

// ---------------------------------------------------------------- folder lists
function renderPathList(box) {
  const key = box.dataset.list;
  const items = DRAFT[key] || [];
  box.innerHTML = items.length ? items.map((p, i) => `
    <div class="pathrow">
      <span class="ico">📁</span><code class="grow" title="${esc(p)}">${esc(p)}</code>
      <button class="small-btn" data-act="change" data-i="${i}">Change…</button>
      <button class="icon-btn" data-act="remove" data-i="${i}" title="Remove">✕</button>
    </div>`).join("") : `<div class="empty">No folders yet.</div>`;
  $$("button", box).forEach((b) => b.addEventListener("click", async () => {
    const i = Number(b.dataset.i);
    if (b.dataset.act === "remove") DRAFT[key].splice(i, 1);
    else {
      const p = await pickFolder(DRAFT[key][i]);
      if (!p) return;
      DRAFT[key][i] = p;
    }
    renderPathList(box); updateDirty();
  }));
}
$$(".add-path").forEach((b) => b.addEventListener("click", async () => {
  const key = b.dataset.list;
  const p = await pickFolder();
  if (!p) return;
  if (!DRAFT[key].includes(p)) DRAFT[key].push(p);
  renderPathList($(`.pathlist[data-list="${key}"]`)); updateDirty();
}));
$$(".browse").forEach((b) => b.addEventListener("click", async () => {
  const input = document.getElementById(b.dataset.target);
  if (input.disabled) return;
  const p = await pickFolder(input.value || (b.dataset.start === "appdata" ? INFO.appdata_dir : ""), b.dataset.root || "data");
  if (!p) return;
  input.value = p;
  input.dispatchEvent(new Event("input"));
}));

// ---------------------------------------------------------------- chips
function renderChips(box) {
  const key = box.dataset.chips;
  const items = DRAFT[key] || [];
  box.innerHTML = items.map((c, i) => `<span class="chip">${esc(c)}<button data-i="${i}" title="Remove">✕</button></span>`).join("") +
    `<input type="text" placeholder="${esc(box.dataset.placeholder || "")}">`;
  $$("button", box).forEach((b) => b.addEventListener("click", () => {
    DRAFT[key].splice(Number(b.dataset.i), 1); renderChips(box); updateDirty();
  }));
  const input = $("input", box);
  const add = () => {
    const v = input.value.replace(/,/g, "").trim();
    if (v && !DRAFT[key].includes(v)) { DRAFT[key].push(v); updateDirty(); }
    input.value = "";
    renderChips(box); $("input", box).focus();
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(); }
    else if (e.key === "Backspace" && !input.value && DRAFT[key].length) {
      DRAFT[key].pop(); renderChips(box); updateDirty(); $("input", box).focus();
    }
  });
  input.addEventListener("blur", () => { if (input.value.trim()) add(); });
  box.onclick = (e) => { if (e.target === box) input.focus(); };
}

// ---------------------------------------------------------------- save / discard
$("#settings-save").addEventListener("click", async () => {
  const payload = { ...clone(DRAFT), sonarr_instances: SAVED.sonarr_instances, radarr_instances: SAVED.radarr_instances };
  $("#settings-save").disabled = true;
  setStatus($("#settings-status"), "Saving…");
  try {
    DRAFT = clone(payload);
    const warnings = await putSettings(payload);
    DRAFT = clone(SAVED); renderAll();
    setStatus($("#settings-status"), "Saved ✔");
    if (warnings.length) toast(warnings.join("\n"), true);
  } catch (e) {
    setStatus($("#settings-status"), e.message, true);
    updateDirty();
  }
});
$("#settings-discard").addEventListener("click", () => { window.settingsDiscard(); setStatus($("#settings-status"), "Changes discarded"); });

// ---------------------------------------------------------------- folder picker
let pickerState = null, pickerRoot = "data";
async function pickerLoad(path) {
  $("#picker-error").textContent = "";
  let data;
  try {
    data = await api(`/api/fs/dirs?root=${pickerRoot}&path=${encodeURIComponent(path || "")}`);
  } catch (e) {
    if (path) {
      $("#picker-error").textContent = `${e.message} — showing the top folder instead.`;
      try { data = await api(`/api/fs/dirs?root=${pickerRoot}`); } catch (e2) { $("#picker-error").textContent = e2.message; return; }
    }
    else { $("#picker-error").textContent = e.message; return; }
  }
  pickerState = data;
  $("#picker-path").value = data.path;
  const rows = [];
  if (data.parent) rows.push(`<li data-path="${esc(data.parent)}" class="up">⬑ ..</li>`);
  rows.push(...data.dirs.map((d) => `<li data-path="${esc(data.path.replace(/\/$/, "") + "/" + d)}">📁 ${esc(d)}</li>`));
  if (!data.dirs.length) rows.push(`<li class="none">No subfolders</li>`);
  $("#picker-list").innerHTML = rows.join("");
  $$("#picker-list li[data-path]").forEach((li) => li.addEventListener("click", () => pickerLoad(li.dataset.path)));
}
function pickFolder(start, root = "data") {
  const dlg = $("#picker");
  pickerRoot = root;
  pickerState = null;
  $("#picker-list").innerHTML = "";
  return new Promise((resolve) => {
    const done = (v) => { dlg.close(); cleanup(); resolve(v); };
    const ok = () => done(pickerState ? pickerState.path : null);
    const cancel = () => done(null);
    const onKey = (e) => { if (e.key === "Enter") { e.preventDefault(); pickerLoad($("#picker-path").value.trim()); } };
    const cleanup = () => {
      $("#picker-ok").removeEventListener("click", ok);
      $("#picker-cancel").removeEventListener("click", cancel);
      $("#picker-path").removeEventListener("keydown", onKey);
      dlg.removeEventListener("cancel", cancel);
    };
    $("#picker-ok").addEventListener("click", ok);
    $("#picker-cancel").addEventListener("click", cancel);
    $("#picker-path").addEventListener("keydown", onKey);
    dlg.addEventListener("cancel", cancel);
    dlg.showModal();
    pickerLoad(start || "");
  });
}
window.pickFolder = pickFolder;

// ---------------------------------------------------------------- connections
const KIND_LABEL = { sonarr: "Sonarr", radarr: "Radarr" };
const DEFAULT_PORT = { sonarr: 8989, radarr: 7878 };
let connStatus = {};   // "kind/name" -> {ok, detail}

function renderInstances(grid) {
  const kind = grid.dataset.kind;
  const list = (SAVED && SAVED[`${kind}_instances`]) || [];
  grid.innerHTML = list.map((inst) => {
    const st = connStatus[`${kind}/${inst.name}`];
    const dot = st ? `<span class="dot ${st.ok ? "ok" : "bad"}" title="${esc(st.detail)}"></span>` : `<span class="dot"></span>`;
    const maps = inst.path_mappings.length
      ? `${inst.path_mappings.length} path mapping${inst.path_mappings.length > 1 ? "s" : ""}`
      : `<span class="warn-text">no path mappings</span>`;
    return `<button class="instance" data-id="${esc(inst.id)}">
      <div class="inst-head">${dot}<b>${esc(inst.name)}</b>${inst.is_4k ? `<span class="badge k4">4K</span>` : ""}</div>
      <div class="muted small">${esc(inst.url)}</div>
      <div class="muted small">${maps}</div>
      ${st && !st.ok ? `<div class="err-text small">${esc(st.detail)}</div>` : ""}
    </button>`;
  }).join("") + `<button class="instance add" data-add="1"><span>＋</span>Add ${KIND_LABEL[kind]}</button>`;
  $$(".instance", grid).forEach((b) => b.addEventListener("click", () =>
    openInstance(kind, b.dataset.add ? null : list.find((i) => i.id === b.dataset.id))));
}

async function testAllConnections() {
  if (!SAVED || !(SAVED.sonarr_instances.length + SAVED.radarr_instances.length)) return;
  try {
    const res = await api("/api/arr/test", { method: "POST" });
    connStatus = Object.fromEntries(res.map((r) => [`${r.kind}/${r.name}`, r]));
    $$(".instance-grid").forEach(renderInstances);
  } catch (e) { /* page still usable */ }
}

// --- editor dialog
let editing = null; // {kind, id, isNew}

function mapRow(m = { remote: "", local: "" }, suggested = false) {
  const tr = document.createElement("tr");
  if (suggested) tr.className = "suggested";
  tr.innerHTML = `
    <td><input type="text" class="m-remote" value="${esc(m.remote)}" placeholder="/tv"></td>
    <td><div class="with-button"><input type="text" class="m-local" value="${esc(m.local)}" placeholder="/data/media/tv">
      <button type="button" class="small-btn m-browse">Browse…</button></div>
      ${suggested ? `<small class="suggest-note">Suggested — check it's right</small>` : ""}</td>
    <td><button type="button" class="icon-btn m-del" title="Remove">✕</button></td>`;
  $(".m-del", tr).addEventListener("click", () => tr.remove());
  $(".m-browse", tr).addEventListener("click", async () => {
    const p = await pickFolder($(".m-local", tr).value);
    if (p) { $(".m-local", tr).value = p; tr.classList.remove("suggested"); }
  });
  $(".m-local", tr).addEventListener("input", () => tr.classList.remove("suggested"));
  return tr;
}

const LOOKS_4K = /uhd|ultra|4k|2160/i;

function renderProfiles(profiles, inst) {
  const box = $("#inst-prof-body");
  editing.profiles = profiles;
  if (!profiles) {
    box.innerHTML = `<div class="muted small">Click <b>Test</b> to load this instance's quality profiles.</div>`;
    return;
  }
  if (!profiles.length) { box.innerHTML = `<div class="muted small">This instance has no quality profiles.</div>`; return; }
  const chosen = new Set((inst && inst.uhd_profile_ids) || []);
  const is4k = (p) => (chosen.size ? chosen.has(p.id) : LOOKS_4K.test(p.name));
  const fb = inst ? inst.fallback_profile_id : null;
  box.innerHTML = `
    <div class="with-unit" style="margin-top:6px"><span>Switch to</span>
      <select id="inst-fallback"><option value="">Don't suggest a profile</option>
        ${profiles.map((p) => `<option value="${p.id}" ${p.id === fb ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></div>
    <div class="muted small" style="margin-top:8px">Profiles that count as 4K:</div>
    <div class="profile-grid">${profiles.map((p) => `<label><input type="checkbox" class="inst-uhd" value="${p.id}" ${is4k(p) ? "checked" : ""}> ${esc(p.name)}</label>`).join("")}</div>`;
}

function readProfileSettings(inst) {
  if (!editing.profiles) {   // never loaded: keep what was saved
    return { uhd_profile_ids: (inst && inst.uhd_profile_ids) || [], fallback_profile_id: inst ? inst.fallback_profile_id : null };
  }
  const fb = $("#inst-fallback") ? $("#inst-fallback").value : "";
  return {
    uhd_profile_ids: $$(".inst-uhd:checked").map((c) => Number(c.value)),
    fallback_profile_id: fb === "" ? null : Number(fb),
  };
}

function readMaps() {
  return $$("#inst-maps tr").map((tr) => ({ remote: $(".m-remote", tr).value.trim(), local: $(".m-local", tr).value.trim() }))
    .filter((m) => m.remote || m.local);
}

function openInstance(kind, inst) {
  editing = { kind, id: inst ? inst.id : Math.random().toString(16).slice(2, 12), isNew: !inst };
  const label = KIND_LABEL[kind];
  const sameKind = SAVED[`${kind}_instances`];
  $("#inst-title").textContent = inst ? `Edit ${label}: ${inst.name}` : `Add ${label}`;
  $("#inst-name").value = inst ? inst.name : (sameKind.length ? `${label} 4K` : label);
  $("#inst-4k").checked = inst ? inst.is_4k : sameKind.length > 0;
  $("#inst-url").value = inst ? inst.url : "";
  $("#inst-url").placeholder = `http://unraid-ip:${DEFAULT_PORT[kind]}`;
  $("#inst-key").value = inst ? inst.api_key : "";
  $("#inst-key").type = "password";
  $("#inst-key-show").textContent = "Show";
  $("#inst-key-hint").textContent = inst ? "Leave as-is to keep the saved key." : `${label} → Settings → General → Security → API Key.`;
  $("#inst-public").value = inst ? inst.public_url : "";
  $("#inst-maps").innerHTML = "";
  (inst ? inst.path_mappings : []).forEach((m) => $("#inst-maps").appendChild(mapRow(m)));
  $("#inst-test-out").innerHTML = "";
  $("#inst-delete").hidden = !inst;
  renderProfiles(null, inst);
  $("#inst").showModal();
  if (inst) {
    $("#inst-prof-body").innerHTML = `<div class="muted small">Loading quality profiles…</div>`;
    api(`/api/arr/profiles?kind=${kind}&id=${encodeURIComponent(inst.id)}`)
      .then((p) => { if (editing && editing.id === inst.id) renderProfiles(p, inst); })
      .catch(() => { if (editing && editing.id === inst.id) renderProfiles(null, inst); });
  }
}

$("#inst-key-show").addEventListener("click", () => {
  const k = $("#inst-key");
  if (k.value.startsWith(MASK)) { toast("The saved key is hidden. Paste a new key to replace it."); return; }
  k.type = k.type === "password" ? "text" : "password";
  $("#inst-key-show").textContent = k.type === "password" ? "Show" : "Hide";
});
$("#inst-add-map").addEventListener("click", () => $("#inst-maps").appendChild(mapRow()));
$("#inst-cancel").addEventListener("click", () => $("#inst").close());

$("#inst-test").addEventListener("click", async () => {
  const out = $("#inst-test-out");
  out.innerHTML = `<div class="muted">Testing…</div>`;
  $("#inst-test").disabled = true;
  try {
    const r = await api("/api/arr/probe", { method: "POST", body: {
      kind: editing.kind, id: editing.id, url: $("#inst-url").value, api_key: $("#inst-key").value, is_4k: $("#inst-4k").checked } });
    const current = SAVED[`${editing.kind}_instances`].find((x) => x.id === editing.id);
    renderProfiles(r.profiles || [], editing.profiles ? { ...(current || {}), ...readProfileSettings(current) } : current);
    const existing = new Set(readMaps().map((m) => m.remote.replace(/\/$/, "")));
    let added = 0;
    for (const rf of r.root_folders) {
      const remote = rf.remote.replace(/\/$/, "");
      if (existing.has(remote)) continue;
      $("#inst-maps").appendChild(mapRow({ remote, local: rf.suggested_local || "" }, true));
      added++;
    }
    out.innerHTML = `<div class="ok-box">✔ Connected to ${esc(r.app)} ${esc(r.version)} —
      ${r.root_folders.length} root folder${r.root_folders.length === 1 ? "" : "s"}
      ${r.root_folders.map((f) => `<div class="small muted"><code>${esc(f.remote)}</code>${f.free_space != null ? ` · ${fmt(f.free_space)} free` : ""}</div>`).join("")}
      ${added ? `<div class="small">Added ${added} mapping${added > 1 ? "s" : ""} below — check the local folders, then Save.</div>` : ""}</div>`;
  } catch (e) {
    out.innerHTML = `<div class="warn">✖ ${esc(e.message)}</div>`;
  } finally { $("#inst-test").disabled = false; }
});

async function saveInstances(kind, list) {
  const payload = clone(SAVED);
  payload[`${kind}_instances`] = list;
  // keep unsaved edits on the other pages out of this save
  return putSettings(payload);
}

$("#inst-save").addEventListener("click", async () => {
  const { kind, id } = editing;
  const inst = {
    id, name: $("#inst-name").value.trim(), url: $("#inst-url").value.trim(), api_key: $("#inst-key").value.trim(),
    public_url: $("#inst-public").value.trim(), is_4k: $("#inst-4k").checked, path_mappings: readMaps(),
    ...readProfileSettings(SAVED[`${kind}_instances`].find((x) => x.id === id)),
  };
  const out = $("#inst-test-out");
  const problem = !inst.name ? "Give it a name" : !inst.url ? "Enter the URL" : !inst.api_key ? "Enter the API key"
    : inst.path_mappings.some((m) => !m.remote || !m.local) ? "Every path mapping needs both a remote and a local folder" : "";
  if (problem) { out.innerHTML = `<div class="warn">${esc(problem)}</div>`; return; }
  const list = clone(SAVED[`${kind}_instances`]);
  const i = list.findIndex((x) => x.id === id);
  if (i >= 0) list[i] = inst; else list.push(inst);
  $("#inst-save").disabled = true;
  try {
    const warnings = await saveInstances(kind, list);
    $("#inst").close();
    toast(`${inst.name} saved` + (warnings.length ? ` — ${warnings.join("; ")}` : ""), warnings.length > 0);
    testAllConnections();
  } catch (e) {
    out.innerHTML = `<div class="warn">${esc(e.message)}</div>`;
  } finally { $("#inst-save").disabled = false; }
});

$("#inst-delete").addEventListener("click", async () => {
  const { kind, id } = editing;
  const inst = SAVED[`${kind}_instances`].find((x) => x.id === id);
  $("#inst").close();
  const ok = await confirmDialog(`Delete ${inst.name}?`,
    `<p>This only removes the connection from this app. Nothing changes in ${KIND_LABEL[kind]}.</p>`, "Delete");
  if (!ok) return;
  try {
    await saveInstances(kind, SAVED[`${kind}_instances`].filter((x) => x.id !== id));
    toast(`${inst.name} removed`);
  } catch (e) { toast(e.message, true); }
});

// ---------------------------------------------------------------- advanced
$("#adv-reset").addEventListener("click", () => { $("#adv-json").value = JSON.stringify(SAVED, null, 2); setStatus($("#adv-status"), ""); });
$("#adv-save").addEventListener("click", async () => {
  let parsed;
  try { parsed = JSON.parse($("#adv-json").value); } catch (e) { return setStatus($("#adv-status"), `Invalid JSON: ${e.message}`, true); }
  try {
    DRAFT = null;
    const warnings = await putSettings(parsed);
    $("#adv-json").value = JSON.stringify(SAVED, null, 2);
    setStatus($("#adv-status"), "Saved ✔" + (warnings.length ? ` — ${warnings.join("; ")}` : ""));
  } catch (e) { if (!DRAFT) DRAFT = clone(SAVED); setStatus($("#adv-status"), e.message, true); }
});
