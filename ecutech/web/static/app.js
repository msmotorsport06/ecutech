"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const S = { meta: null, project: null, map: null, sel: null, hexOff: 0 };

// ------------------------------------------------------------------ utils
async function api(path, opts = {}) {
  const o = { ...opts };
  if (o.json !== undefined) { o.body = JSON.stringify(o.json); o.headers = { "Content-Type": "application/json" }; delete o.json; }
  const r = await fetch(path, o);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch (_) {}
    throw new Error(msg);
  }
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r;
}
function toast(msg, err = false) {
  const d = document.createElement("div");
  d.textContent = msg; if (err) d.className = "err";
  $("#toast").appendChild(d); setTimeout(() => d.remove(), err ? 7000 : 3500);
}
async function busy(text, fn) {
  $("#busyText").textContent = text; $("#busy").hidden = false;
  try { return await fn(); } catch (e) { toast(e.message, true); } finally { $("#busy").hidden = true; }
}
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = v => (v === null || v === undefined || Number.isNaN(v)) ? "" : Math.abs(v) < 1e-9 ? "0" :
  (Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(Math.abs(v) < 2 ? 3 : 2));
const hex = n => "0x" + n.toString(16).toUpperCase().padStart(6, "0");
const fuelLabel = { petrol: "Essence", diesel: "Diesel", unknown: "Inconnu" };

// ------------------------------------------------------------------ init
async function init() {
  S.meta = await api("/api/meta");
  $("#trackNotice").textContent = S.meta.track_notice;
  if (localStorage.getItem("ecutech-track-ok") !== "1") $("#disclaimer").hidden = false;
  $("#acceptBtn").onclick = () => { localStorage.setItem("ecutech-track-ok", "1"); $("#disclaimer").hidden = true; };
  const lic = S.meta.license;
  $("#licence").textContent = lic.dev ? "Build développeur" : (lic.valid ? `Licence ${lic.tier} — ${lic.name}` : "Mode démo");
  $("#licence").title = "Poste : " + lic.machine;
  $("#licence").onclick = async () => {
    const key = prompt("Clé de licence ECUTech :\n(identifiant poste : " + lic.machine + ")");
    if (!key) return;
    const r = await api("/api/license", { method: "POST", json: { key } });
    if (r.valid) { toast("Licence activée"); location.reload(); } else toast(r.reason || "Clé invalide", true);
  };
  const projects = await api("/api/projects");
  for (const p of projects) $("#recent").insertAdjacentHTML("beforeend", `<option value="${p.id}">${esc(p.name)}</option>`);
  renderSolutions();
  $("#mmPreset").innerHTML = Object.entries(S.meta.multimap_presets || {})
    .map(([k, names]) => `<option value="${k}">${esc(names.join(" / "))}</option>`).join("");
}

function setProject(state) {
  S.project = state;
  $("#empty").hidden = true; $("#app").hidden = false;
  renderEcu(); renderMapList(); renderHistory(); renderExport();
  if (S.map && !state.maps.find(m => m.id === S.map.id)) { S.map = null; $("#mapView").hidden = true; $("#mapEmpty").hidden = false; }
  else if (S.map) loadMap(S.map.id);
}

function renderEcu() {
  const p = S.project, i = p.info;
  $("#ecuCard").innerHTML = `
    <h3>${esc(p.name)}</h3>
    <div class="kv">
      <span>Calculateur</span><span>${esc(i.manufacturer)} ${esc(i.family)}</span>
      <span>Logiciel</span><span>${esc(i.software_ids.slice(0, 3).join(", ") || "—")}</span>
      <span>Matériel</span><span>${esc(i.hardware_ids.slice(0, 2).join(", ") || "—")}</span>
      <span>Taille</span><span>${(i.size / 1024).toFixed(0)} Ko · ${i.endian_guess.toUpperCase()}</span>
      <span>Carburant</span><span><select id="fuelSel">${["petrol", "diesel", "unknown"].map(f =>
        `<option value="${f}" ${f === p.fuel ? "selected" : ""}>${fuelLabel[f]}</option>`).join("")}</select></span>
      <span>Cartes</span><span>${p.maps.length} (${p.maps.filter(m => m.category !== "unknown").length} identifiées)</span>
      <span>Modifié</span><span>${p.modified_zones} zone(s)</span>
    </div>`;
  $("#fuelSel").onchange = async e => setProject(await api(`/api/projects/${p.id}`, { method: "PATCH", json: { fuel: e.target.value } }));
}

function confClass(m) {
  if (m.source === "user") return ["user", "manuel"];
  if (m.source === "mappack") return ["user", "mappack"];
  const c = m.confidence;
  return [c >= 0.75 ? "hi" : c >= 0.55 ? "mid" : "lo", Math.round(c * 100) + "%"];
}

function renderMapList() {
  const f = $("#mapFilter").value.toLowerCase(), hide = $("#hideUnknown").checked;
  const maps = S.project.maps.filter(m => (!hide || m.category !== "unknown") &&
    (!f || (m.name + m.category_label + m.address_hex).toLowerCase().includes(f)));
  $("#mapList").innerHTML = maps.map(m => {
    const [cls, lab] = confClass(m);
    return `<li data-id="${m.id}" class="${S.map && S.map.id === m.id ? "active" : ""}">
      <div style="min-width:0"><div class="nm">${esc(m.name)}</div>
      <div class="sub">${m.address_hex} · ${m.rows}×${m.cols} · ${esc(m.category_label)}</div></div>
      <span class="conf ${cls}">${lab}</span></li>`;
  }).join("");
  $$("#mapList li").forEach(li => li.onclick = () => { loadMap(li.dataset.id); switchTab("map"); });
}

function renderHistory() {
  $("#undoBtn").disabled = !S.project.can_undo;
  $("#redoBtn").disabled = !S.project.can_redo;
}

// ------------------------------------------------------------------ carte
async function loadMap(id) {
  const keepSel = S.map && S.map.id === id ? S.sel : null;
  S.map = await api(`/api/projects/${S.project.id}/maps/${id}`);
  S.sel = keepSel;
  $("#mapEmpty").hidden = true; $("#mapView").hidden = false;
  $$("#mapList li").forEach(li => li.classList.toggle("active", li.dataset.id === id));
  renderMap();
}

function cellValue(r, c) {
  const m = S.map, v = m.values[r][c], o = m.original[r][c], mode = $("#viewMode").value;
  if (mode === "diff") return v - o;
  if (mode === "pct") return o ? (v - o) / Math.abs(o) * 100 : 0;
  if (mode === "orig") return o;
  return v;
}

function heat(t) { // 0..1 → bleu → vert → jaune → rouge
  const stops = [[47, 111, 214], [47, 191, 113], [242, 207, 75], [225, 6, 0]];
  t = Math.max(0, Math.min(1, t)) * (stops.length - 1);
  const i = Math.min(stops.length - 2, Math.floor(t)), f = t - i;
  const c = stops[i].map((a, k) => Math.round(a + (stops[i + 1][k] - a) * f));
  return `rgb(${c[0]},${c[1]},${c[2]})`;
}

function renderMap() {
  const m = S.map;
  $("#mapTitle").textContent = m.name;
  $("#mapMeta").textContent = `${m.address_hex} · ${m.rows}×${m.cols} · ${m.dtype}/${m.endian} · ×${m.factor} ${m.offset ? (m.offset > 0 ? "+" : "") + m.offset : ""} ${m.unit} · ${m.category_label} · ${m.source}` + (m.notes ? " — " + m.notes : "");
  const vals = [];
  for (let r = 0; r < m.rows; r++) for (let c = 0; c < m.cols; c++) vals.push(cellValue(r, c));
  const mode = $("#viewMode").value;
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (mode === "diff" || mode === "pct") { const a = Math.max(Math.abs(lo), Math.abs(hi)) || 1; lo = -a; hi = a; }
  const xk = m.x_axis ? (S.meta.axis_kinds[m.x_axis.kind] || "") : "", yk = m.y_axis ? (S.meta.axis_kinds[m.y_axis.kind] || "") : "";
  let h = `<thead><tr><th title="${esc(yk)} \\ ${esc(xk)}">${esc(yk.slice(0, 6))}\\${esc(xk.slice(0, 6))}</th>` +
    m.x.map(v => `<th>${fmt(v)}</th>`).join("") + "</tr></thead><tbody>";
  for (let r = 0; r < m.rows; r++) {
    h += `<tr><th>${fmt(m.y[r])}</th>`;
    for (let c = 0; c < m.cols; c++) {
      const v = cellValue(r, c), changed = Math.abs(m.values[r][c] - m.original[r][c]) > 1e-9;
      const t = hi > lo ? (v - lo) / (hi - lo) : 0.5;
      h += `<td data-r="${r}" data-c="${c}" class="${changed ? "chg" : ""}" style="background:${heat(t)}">${fmt(v)}</td>`;
    }
    h += "</tr>";
  }
  $("#grid").innerHTML = h + "</tbody>";
  bindGrid(); drawChart(); renderDef(); paintSel();
}

function bindGrid() {
  let down = null;
  $$("#grid td").forEach(td => {
    td.onmousedown = e => { down = [+td.dataset.r, +td.dataset.c]; S.sel = { r0: down[0], r1: down[0], c0: down[1], c1: down[1] }; paintSel(); e.preventDefault(); };
    td.onmouseenter = () => { if (!down) return; const r = +td.dataset.r, c = +td.dataset.c;
      S.sel = { r0: Math.min(r, down[0]), r1: Math.max(r, down[0]), c0: Math.min(c, down[1]), c1: Math.max(c, down[1]) }; paintSel(); };
    td.ondblclick = () => editCell(td);
  });
  document.onmouseup = () => { down = null; };
}
function paintSel() {
  $$("#grid td").forEach(td => {
    const r = +td.dataset.r, c = +td.dataset.c, s = S.sel;
    td.classList.toggle("sel", !!s && r >= s.r0 && r <= s.r1 && c >= s.c0 && c <= s.c1);
  });
}
function editCell(td) {
  const r = +td.dataset.r, c = +td.dataset.c;
  const inp = document.createElement("input"); inp.type = "number"; inp.step = "any"; inp.value = S.map.values[r][c];
  td.textContent = ""; td.appendChild(inp); inp.focus(); inp.select();
  const commit = async () => {
    const v = parseFloat(inp.value);
    if (Number.isNaN(v) || v === S.map.values[r][c]) return renderMap();
    const values = S.map.values.map(row => row.slice()); values[r][c] = v;
    await busy("Écriture…", async () => { S.map = await api(`/api/projects/${S.project.id}/maps/${S.map.id}/edit`, { method: "POST", json: { values } }); renderMap(); refresh(); });
  };
  inp.onkeydown = e => { if (e.key === "Enter") commit(); if (e.key === "Escape") renderMap(); };
  inp.onblur = commit;
}
async function applyOp(op) {
  const value = parseFloat($("#opValue").value);
  if (Number.isNaN(value)) return toast("Valeur invalide", true);
  const s = S.sel || { r0: 0, r1: S.map.rows - 1, c0: 0, c1: S.map.cols - 1 };
  await busy("Écriture…", async () => {
    S.map = await api(`/api/projects/${S.project.id}/maps/${S.map.id}/edit`, { method: "POST",
      json: { operation: op, value, rows: [s.r0, s.r1], cols: [s.c0, s.c1] } });
    renderMap(); refresh();
  });
}

function drawChart() {
  const cv = $("#chart"), m = S.map, ctx = cv.getContext("2d");
  cv.width = cv.clientWidth * devicePixelRatio; cv.height = 220 * devicePixelRatio;
  ctx.scale(devicePixelRatio, devicePixelRatio);
  const W = cv.clientWidth, H = 220, pad = 36;
  ctx.clearRect(0, 0, W, H);
  const all = m.values.flat().concat(m.original.flat());
  const lo = Math.min(...all), hi = Math.max(...all) || 1, xs = m.x;
  const X = i => pad + (W - 2 * pad) * (m.cols > 1 ? i / (m.cols - 1) : 0.5);
  const Y = v => H - pad + (pad * 2 - H) * (hi > lo ? (v - lo) / (hi - lo) : 0.5);
  ctx.strokeStyle = "#2a3038"; ctx.fillStyle = "#8b95a3"; ctx.font = "11px system-ui";
  for (let k = 0; k <= 4; k++) { const v = lo + (hi - lo) * k / 4, y = Y(v); ctx.beginPath(); ctx.moveTo(pad, y); ctx.lineTo(W - pad, y); ctx.stroke(); ctx.fillText(fmt(v), 2, y + 4); }
  xs.forEach((v, i) => { if (m.cols <= 16 || i % 2 === 0) ctx.fillText(fmt(v), X(i) - 10, H - 12); });
  const rows = m.rows <= 12 ? [...Array(m.rows).keys()] : [...Array(12).keys()].map(k => Math.round(k * (m.rows - 1) / 11));
  rows.forEach((r, k) => {
    const col = heat(rows.length > 1 ? k / (rows.length - 1) : 1);
    for (const [src, dash] of [[m.original, [4, 4]], [m.values, []]]) {
      ctx.setLineDash(dash); ctx.strokeStyle = col; ctx.lineWidth = dash.length ? 1 : 2; ctx.beginPath();
      src[r].forEach((v, i) => i ? ctx.lineTo(X(i), Y(v)) : ctx.moveTo(X(i), Y(v))); ctx.stroke();
    }
  });
  ctx.setLineDash([]);
}

function renderDef() {
  const m = S.map, cats = S.meta.categories, kinds = S.meta.axis_kinds;
  const opt = (obj, cur) => Object.entries(obj).map(([k, v]) => `<option value="${k}" ${k === cur ? "selected" : ""}>${esc(v)}</option>`).join("");
  const ax = (a, key) => a ? `<label>Axe ${key.toUpperCase()} : nature<select name="${key}_kind">${opt(kinds, a.kind)}</select></label>
    <label>Axe ${key.toUpperCase()} : facteur / offset<span class="row"><input name="${key}_factor" value="${a.factor}"><input name="${key}_offset" value="${a.offset}"></span></label>` : "";
  $("#defForm").innerHTML = `
    <label>Nom<input name="name" value="${esc(m.name)}"></label>
    <label>Catégorie<select name="category">${opt(cats, m.category)}</select></label>
    <label>Facteur<input name="factor" value="${m.factor}"></label>
    <label>Offset<input name="offset" value="${m.offset}"></label>
    <label>Unité<input name="unit" value="${esc(m.unit)}"></label>
    <label>Type<select name="dtype">${["u8", "s8", "u16", "s16", "u32", "s32", "f32"].map(t => `<option ${t === m.dtype ? "selected" : ""}>${t}</option>`).join("")}</select></label>
    ${ax(m.x_axis, "x")}${ax(m.y_axis, "y")}
    <div class="row"><button class="btn primary small" type="submit">Enregistrer</button>
    <button class="btn danger small" type="button" id="delMap">Supprimer la définition</button></div>`;
  $("#defForm").onsubmit = async e => {
    e.preventDefault();
    const f = new FormData(e.target), body = {};
    for (const k of ["name", "category", "unit", "dtype"]) body[k] = f.get(k);
    body.factor = parseFloat(f.get("factor")); body.offset = parseFloat(f.get("offset"));
    for (const k of ["x", "y"]) if (f.get(k + "_kind")) body[k + "_axis"] = { kind: f.get(k + "_kind"), factor: parseFloat(f.get(k + "_factor")), offset: parseFloat(f.get(k + "_offset")) };
    await busy("Enregistrement…", async () => { S.map = await api(`/api/projects/${S.project.id}/maps/${m.id}`, { method: "PATCH", json: body }); renderMap(); refresh(); toast("Définition enregistrée"); });
  };
  $("#delMap").onclick = async () => { if (confirm("Supprimer cette définition (le fichier n'est pas modifié) ?")) setProject(await api(`/api/projects/${S.project.id}/maps/${m.id}`, { method: "DELETE" })); };
}

// --------------------------------------------------------------- solutions
function paramInput(sid, p) {
  const id = `p-${sid}-${p.key}`;
  if (p.type === "bool") return `<input type="checkbox" id="${id}" ${p.default ? "checked" : ""}>`;
  if (p.type === "choice") return `<select id="${id}">${p.choices.map(c => `<option ${c === p.default ? "selected" : ""}>${c}</option>`).join("")}</select>`;
  return `<input type="number" step="any" id="${id}" value="${p.default}" ${p.min !== null ? `min="${p.min}"` : ""} ${p.max !== null ? `max="${p.max}"` : ""}>`;
}
function renderSolutions() {
  $("#solutionCards").innerHTML = S.meta.solutions.map(s => `
    <div class="card sol"><h3>${esc(s.name)}<span class="muted">${s.fuel === "any" ? "" : fuelLabel[s.fuel]}</span></h3>
    <div class="muted">${esc(s.description)}</div>
    <div class="params">${s.params.map(p => `<label title="${esc(p.help)}" class="${p.key === "max_mode" ? "maxrow" : ""}">${esc(p.label)} ${p.unit ? "(" + esc(p.unit) + ")" : ""}${paramInput(s.id, p)}</label>`).join("")}</div>
    <button class="btn primary small" data-sol="${s.id}">Aperçu</button></div>`).join("") +
    `<div class="card"><h3>Non fourni</h3><div class="muted">${Object.values(S.meta.refused).map(esc).join(", ")}
      (dispositifs d'invalidation antipollution).</div></div>`;
  $$("[data-sol]").forEach(b => b.onclick = () => previewSolution(b.dataset.sol));
  // Case « Pousser au maximum » : remplit les champs avec le préréglage maxi
  for (const s of S.meta.solutions) {
    const box = $(`#p-${s.id}-max_mode`); if (!box) continue;
    const card = box.closest(".sol");
    box.onchange = () => {
      card.classList.toggle("maxed", box.checked);
      for (const p of s.params) {
        if (p.key === "max_mode") continue;
        const el = $(`#p-${s.id}-${p.key}`), v = box.checked && p.key in s.max_preset ? s.max_preset[p.key] : p.default;
        if (p.type === "bool") el.checked = !!v; else el.value = v;
        el.disabled = box.checked && p.key in s.max_preset;
      }
    };
  }
}
async function previewSolution(sid) {
  if (!S.project) return toast("Chargez d'abord un fichier", true);
  const s = S.meta.solutions.find(x => x.id === sid), params = {};
  for (const p of s.params) { const el = $(`#p-${sid}-${p.key}`); params[p.key] = p.type === "bool" ? el.checked : el.value; }
  const res = await busy("Calcul de la solution…", () => api(`/api/projects/${S.project.id}/solutions/${sid}/preview`, { method: "POST", json: { params } }));
  if (res) renderPreview(res, $("#preview"), s.name);
}
function renderPreview(res, el, title) {
  const rows = res.modifications.map(m => `<tr><td><a href="#" data-map="${m.map_id}">${esc(m.map_name)}</a><div class="muted">${esc(m.category_label)}</div></td>
    <td>${esc(m.description)}</td><td>${m.cells_changed}/${m.cells}</td><td>${fmt(m.delta_min)} … ${fmt(m.delta_max)}</td></tr>`).join("");
  el.innerHTML = `<div class="card"><h3>Aperçu — ${esc(title)}${res.profile === "track" ? '<span class="profile">profil piste — maximum</span>' : ""}</h3>
    ${res.notes.map(n => `<div class="note">${esc(n)}</div>`).join("")}
    ${res.modifications.length ? `<table class="mods"><tr><th>Carte</th><th>Modification</th><th>Cellules</th><th>Δ</th></tr>${rows}</table>` : "<p class='muted'>Aucune modification.</p>"}
    ${res.warnings.map(w => `<div class="warn">⚠ ${esc(w)}</div>`).join("")}
    ${res.modifications.length ? `<button class="btn primary" id="applyBtn-${el.id}">Appliquer au fichier</button>` : ""}</div>`;
  $$("[data-map]", el).forEach(a => a.onclick = e => { e.preventDefault(); loadMap(a.dataset.map); switchTab("map"); });
  const btn = $(`#applyBtn-${el.id}`, el);
  if (btn) btn.onclick = () => busy("Application…", async () => { setProject(await api(`/api/projects/${S.project.id}/apply`, { method: "POST" })); el.innerHTML = ""; toast(`${title} appliqué`); });
}

// -------------------------------------------------------------------- IA
$("#aiClassify").onclick = () => busy("Identification par IA…", async () => {
  const r = await api(`/api/projects/${S.project.id}/ai/classify`, { method: "POST" });
  setProject(r.state); $("#aiClassifyOut").textContent = `${r.applied} carte(s) mises à jour. ${r.notes || ""}`;
});
$("#aiPlan").onclick = () => busy("L'IA prépare le plan…", async () => {
  const res = await api(`/api/projects/${S.project.id}/ai/plan`, { method: "POST", json: { goal: $("#aiGoal").value, request: $("#aiRequest").value, max_mode: $("#aiMax").checked } });
  renderPreview(res, $("#aiPreview"), "IA : " + $("#aiGoal").value);
});

// ----------------------------------------------------------------- export
async function renderExport() {
  const p = S.project;
  const diff = await api(`/api/projects/${p.id}/diff`);
  $("#diffList").innerHTML = diff.length ? `<table class="mods"><tr><th>Adresse</th><th>Octets</th><th>Carte</th></tr>` +
    diff.slice(0, 300).map(d => `<tr><td>${hex(d.start)}</td><td>${d.length}</td><td>${esc(d.maps.join(", "))}</td></tr>`).join("") + "</table>"
    : "<p class='muted'>Fichier identique à l'origine.</p>";
  $("#journal").innerHTML = p.journal.slice().reverse().map(j => `<li>${new Date(j.at * 1000).toLocaleTimeString()} — ${esc(j.text)}</li>`).join("");
  $("#checksumInfo").textContent = p.checksums.length ? `${p.checksums.length} bloc(s) de checksum connus.`
    : "Aucun checksum connu pour ce calculateur : corrigez-le avec votre outil d'écriture.";
  await renderProfiles();
  await renderA2lLibrary();
}
async function renderA2lLibrary() {
  const panel = $("#a2lLibPanel"); if (!panel) return;
  const data = await api(`/api/projects/${S.project.id}/a2l-library`);
  const list = data.matches || [];
  if (!list.length) { panel.innerHTML = "<p class='muted'>Bibliothèque vide.</p>"; return; }
  panel.innerHTML = list.map(e => {
    const badge = e.matched ? `<span class="badge ok">EPK trouvé dans le .bin</span>` : "";
    return `<div class="profile-row">
      <div><b>${esc(e.file)}</b> ${badge}<br>
        <span class="muted">EPK ${esc(e.epk || "—")} · ${e.characteristics} cartes · ${esc(e.source)}</span></div>
      <div class="profile-act">
        <button class="btn small primary" data-a2llib="${e.id}">Appliquer</button>
        ${e.source === "user" ? `<button class="btn small danger" data-a2ldel="${e.id}">✕</button>` : ""}
      </div></div>`;
  }).join("");
}
async function renderProfiles() {
  const panel = $("#profilesPanel"); if (!panel) return;
  const data = await api(`/api/projects/${S.project.id}/profiles`);
  const sugg = Object.fromEntries((data.suggestions || []).map(s => [s.id, s]));
  const avail = (S.meta.profiles || []);
  panel.innerHTML = avail.map(a => {
    const s = sugg[a.id] || {};
    const fws = data.firmwares[a.id] || [];
    const badge = s.matched ? `<span class="badge ok">firmware détecté : ${esc(s.firmware)}</span>`
      : (s.same_family ? `<span class="badge">même famille</span>` : "");
    const sel = fws.length > 1
      ? `<select id="fw-${a.id}">${fws.map(f => `<option value="${esc(f.idstring || f.name)}" ${s.firmware && (f.idstring === s.firmware) ? "selected" : ""}>${esc(f.name)} (${f.maps})</option>`).join("")}</select>`
      : "";
    return `<div class="profile-row">
      <div><b>${esc(a.title)}</b> ${badge}<br><span class="muted">${esc(a.note)}</span></div>
      <div class="profile-act">${sel}<button class="btn small primary" data-profile="${a.id}">Appliquer</button></div>
    </div>`;
  }).join("");
}
$("#downloadBin").onclick = () => { location.href = `/api/projects/${S.project.id}/download?checksum=${$("#fixChecksum").checked}`; };
$("#dlPack").onclick = () => { location.href = `/api/projects/${S.project.id}/mappack`; };
$("#dlCsv").onclick = () => { location.href = `/api/projects/${S.project.id}/mappack?fmt=csv`; };
$("#csvBtn").onclick = () => { location.href = `/api/projects/${S.project.id}/maps/${S.map.id}/csv`; };
$("#libPack").onclick = () => busy("Enregistrement…", async () => { const r = await api(`/api/projects/${S.project.id}/mappack/library`, { method: "POST" }); toast("Ajouté : " + r.saved); });
$("#packInput").onchange = e => busy("Import du mappack…", async () => {
  const fd = new FormData(); fd.append("file", e.target.files[0]);
  const r = await api(`/api/projects/${S.project.id}/mappack`, { method: "POST", body: fd });
  setProject(r.state); toast(`Mappack importé. ${r.log.slice(0, 3).join(" · ")}`); e.target.value = "";
});
$("#xdfInput").onchange = e => busy("Import de la définition XDF…", async () => {
  const fd = new FormData(); fd.append("file", e.target.files[0]);
  const r = await api(`/api/projects/${S.project.id}/xdf`, { method: "POST", body: fd });
  setProject(r.state);
  toast(`XDF « ${r.name} » importé : ${r.imported} carte(s).` + (r.warnings.length ? ` ${r.warnings.length} avert.` : ""));
  e.target.value = "";
});
$("#a2lInput").onchange = e => busy("Import de la définition A2L (Bosch)…", async () => {
  const fd = new FormData(); fd.append("file", e.target.files[0]);
  const r = await api(`/api/projects/${S.project.id}/a2l`, { method: "POST", body: fd });
  setProject(r.state);
  toast(`A2L « ${r.name} » importé : ${r.imported} carte(s) (offset 0x${(r.address_offset || 0).toString(16)}).`
    + (r.warnings.length ? ` ${r.warnings.length} avert.` : ""), r.warnings.length > 0);
  e.target.value = "";
});
$("#profilesPanel").onclick = e => {
  const btn = e.target.closest("[data-profile]"); if (!btn) return;
  const id = btn.dataset.profile, fwSel = $(`#fw-${id}`);
  busy("Application du profil constructeur…", async () => {
    const r = await api(`/api/projects/${S.project.id}/profile`, {
      method: "POST", json: { id, firmware: fwSel ? fwSel.value : null } });
    setProject(r.state);
    toast(`Profil appliqué : ${r.imported} carte(s)` + (r.warnings.length ? ` · ${r.warnings.length} avert.` : ""));
  });
};
$("#a2lLibInput").onchange = e => busy("Ajout à la bibliothèque A2L…", async () => {
  const fd = new FormData(); fd.append("file", e.target.files[0]);
  const r = await api(`/api/a2l-library/import`, { method: "POST", body: fd });
  toast(`${r.added.length} A2L ajouté(s). Bibliothèque : ${r.total}.`);
  await renderA2lLibrary(); e.target.value = "";
});
$("#a2lLibPanel").onclick = e => {
  const applyBtn = e.target.closest("[data-a2llib]");
  const delBtn = e.target.closest("[data-a2ldel]");
  if (applyBtn) {
    busy("Application de l'A2L…", async () => {
      const r = await api(`/api/projects/${S.project.id}/a2l-library/${applyBtn.dataset.a2llib}`, { method: "POST" });
      setProject(r.state);
      toast(`A2L « ${r.name} » appliqué : ${r.imported} carte(s) (offset 0x${(r.address_offset || 0).toString(16)}).`
        + (r.warnings.length ? ` ${r.warnings.length} avert.` : ""), r.warnings.length > 0);
    });
  } else if (delBtn) {
    busy("Suppression…", async () => {
      await api(`/api/a2l-library/${delBtn.dataset.a2ldel}`, { method: "DELETE" });
      await renderA2lLibrary();
    });
  }
};
$("#resetBtn").onclick = async () => { if (confirm("Restaurer le fichier d'origine ? (annulable)")) setProject(await api(`/api/projects/${S.project.id}/reset`, { method: "POST" })); };

// -------------------------------------------------------------------- hex
async function renderHex() {
  const r = await api(`/api/projects/${S.project.id}/hex?offset=${S.hexOff}&length=512`);
  const bytes = r.data.match(/../g) || [], ch = new Set(r.changed);
  let out = "";
  for (let i = 0; i < bytes.length; i += 16) {
    out += hex(r.offset + i) + "  ";
    out += bytes.slice(i, i + 16).map((b, k) => ch.has(i + k) ? `<span class="c">${b}</span>` : b).join(" ");
    out += "  " + bytes.slice(i, i + 16).map(b => { const c = parseInt(b, 16); return c >= 32 && c < 127 ? esc(String.fromCharCode(c)) : "."; }).join("") + "\n";
  }
  $("#hex").innerHTML = out;
}
$("#hexGo").onclick = () => { S.hexOff = parseInt($("#hexOffset").value, 16) || parseInt($("#hexOffset").value) || 0; renderHex(); };
$("#hexPrev").onclick = () => { S.hexOff = Math.max(0, S.hexOff - 512); renderHex(); };
$("#hexNext").onclick = () => { S.hexOff += 512; renderHex(); };

// ------------------------------------------------------------------- multimap
function renderMultimap() {
  const b = S.project.banks || [];
  const byId = Object.fromEntries(S.project.maps.map(m => [m.id, m]));
  $("#banksList").innerHTML = b.length ? b.map(g =>
    `<div>• <b>${g.count} cartes</b> ${g.rows}×${g.cols} [${g.kind === "shared_axis" ? "axes partagés" : "copies"}] —
     ${esc(g.map_ids.map(i => byId[i] ? byId[i].name : i).join(", "))}</div>`).join("")
    : "Aucun banc alternatif détecté.";
  const sel = S.project.maps.filter(m => m.category === "map_switch");
  if (sel.length) $("#banksList").innerHTML += sel.map(m => `<div>↳ sélecteur : ${esc(m.name)} (${m.address_hex})</div>`).join("");
  $("#mmCapable").textContent = S.project.multimap_capable
    ? "✔ Profil multimap présent : commutation interne possible."
    : "Commutation interne indisponible pour ce calculateur (fichiers séparés uniquement).";
}
$("#mmBuild") && ($("#mmBuild").onclick = () => busy("Génération des variantes…", async () => {
  const switched = $("#mmSwitched").value === "1";
  const res = await api(`/api/projects/${S.project.id}/multimap`, { method: "POST",
    json: { preset: $("#mmPreset").value, max_mode: $("#mmMax").checked, switched } });
  if (res.state) setProject(res.state);
  const rows = res.variants.map((v, i) => `<tr><td>${esc(v.name)}</td><td>${esc(v.summary.join(", ") || "origine")}</td>
    <td>${v.changed_bytes} o</td><td>${v.has_data && !switched ? `<a href="/api/projects/${S.project.id}/multimap/${i}/download">télécharger .bin</a>` : (switched ? "intégré" : "")}</td></tr>`).join("");
  $("#mmResult").innerHTML = `<table class="mods"><tr><th>Variante</th><th>Contenu</th><th>Δ</th><th></th></tr>${rows}</table>
    ${res.switched ? '<div class="note">Fichier unique commutable généré : téléchargez-le dans l\'onglet Export.</div>' : ""}
    ${res.warnings.map(w => `<div class="warn">⚠ ${esc(w)}</div>`).join("")}`;
}));

// ------------------------------------------------------------- navigation
function switchTab(name) {
  $$(".tabs button").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach(t => t.hidden = t.id !== "tab-" + name);
  if (name === "hex" && S.project) { if (S.map && !S.hexOff) S.hexOff = S.map.address & ~0xF; renderHex(); }
  if (name === "export" && S.project) renderExport();
  if (name === "multimap" && S.project) renderMultimap();
}
$$(".tabs button").forEach(b => b.onclick = () => switchTab(b.dataset.tab));
async function refresh() { setProject(await api(`/api/projects/${S.project.id}`)); }

$("#fileInput").onchange = e => busy("Analyse du fichier et détection des cartographies…", async () => {
  const fd = new FormData(); fd.append("file", e.target.files[0]);
  const th = $("#thorough").checked;
  S.map = null; setProject(await api(`/api/projects?thorough=${th}`, { method: "POST", body: fd })); e.target.value = "";
  toast(`${S.project.maps.length} cartographies détectées`);
});
$$("[data-demo]").forEach(b => b.onclick = () => busy("Génération du fichier de démo…", async () => {
  S.map = null; setProject(await api(`/api/projects/demo?fuel=${b.dataset.demo}`, { method: "POST" }));
}));
$("#recent").onchange = e => e.target.value && busy("Ouverture…", async () => { S.map = null; setProject(await api(`/api/projects/${e.target.value}`)); });
$("#rescanBtn").onclick = () => busy("Nouvelle détection…", async () => setProject(await api(`/api/projects/${S.project.id}/scan?thorough=${$("#thorough").checked}`, { method: "POST" })));
$("#undoBtn").onclick = async () => setProject(await api(`/api/projects/${S.project.id}/undo`, { method: "POST" }));
$("#redoBtn").onclick = async () => setProject(await api(`/api/projects/${S.project.id}/redo`, { method: "POST" }));
$("#mapFilter").oninput = renderMapList;
$("#hideUnknown").onchange = renderMapList;
$("#viewMode").onchange = renderMap;
$$("[data-op]").forEach(b => b.onclick = () => applyOp(b.dataset.op));
$("#addMapBtn").onclick = async () => {
  const a = prompt("Adresse des données (hex, ex. 1A024) :"); if (!a) return;
  const dims = prompt("Lignes x colonnes (ex. 8x10) :", "8x10"); if (!dims) return;
  const [rows, cols] = dims.toLowerCase().split("x").map(Number);
  const dtype = prompt("Type (u8, s8, u16, s16) :", "u16") || "u16";
  await busy("Ajout…", async () => setProject(await api(`/api/projects/${S.project.id}/maps`, { method: "POST",
    json: { address: parseInt(a, 16), rows, cols, dtype, endian: S.project.info.endian_guess } })));
};
window.addEventListener("resize", () => S.map && drawChart());
init();
