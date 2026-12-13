/* PotetVision — interface web */
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = (n, d = 2) => n == null ? "–" : Number(n).toLocaleString("fr-FR", {minimumFractionDigits: d, maximumFractionDigits: d});
const fmt0 = n => n == null ? "–" : Number(n).toLocaleString("fr-FR");

const S = {me: null, lic: null, sys: null, project: null, image: null, zonesSel: new Set(), mode: null, sel: null,
           scoreMin: 0, colorBy: "validation", tab: "data", pollTimer: null};
const ROLE = {administrateur: "Administrateur", utilisateur: "Agent", fournisseur: "Support fournisseur"};

async function api(method, url, body, form = false) {
  const opt = {method, headers: {"X-Requested-With": "PotetVision"}, credentials: "same-origin"};
  if (body !== undefined) {
    if (form) opt.body = body; else { opt.body = JSON.stringify(body); opt.headers["Content-Type"] = "application/json"; }
  }
  const r = await fetch(url, opt);
  if (r.status === 401 && !url.includes("/auth/")) { showLogin("Votre session a expiré : reconnectez-vous."); throw new Error("Session expirée"); }
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (r.status === 403 && data && String(data.detail).startsWith("Changement de mot de passe")) { showPwForm(); throw new Error(data.detail); }
  if (!r.ok) { const e = new Error((data && data.detail) ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : r.statusText); e.status = r.status; throw e; }
  return data;
}
function toast(msg, err = false) {
  const t = document.createElement("div");
  t.className = "toast" + (err ? " err" : ""); t.textContent = msg;
  document.body.appendChild(t); setTimeout(() => t.remove(), err ? 6000 : 3500);
}
const fail = e => toast(e.message || String(e), true);
function modal(title, html, onOk, okLabel = "Valider", wide = false) {
  const bg = document.createElement("div");
  bg.className = "modal-bg";
  bg.innerHTML = `<div class="modal" ${wide ? 'style="width:720px"' : ""}><h3>${esc(title)}</h3><div class="mb">${html}</div>
    <div class="foot"><button class="btn ghost" data-x>${onOk ? "Annuler" : "Fermer"}</button>${onOk ? `<button class="btn" data-ok>${esc(okLabel)}</button>` : ""}</div></div>`;
  document.body.appendChild(bg);
  const close = () => bg.remove();
  $("[data-x]", bg).onclick = close;
  bg.addEventListener("mousedown", e => { if (e.target === bg) close(); });
  if (onOk) $("[data-ok]", bg).onclick = async () => {
    try { if (await onOk(bg) !== false) close(); } catch (e) { fail(e); }
  };
  return bg;
}
function download(url) { const a = document.createElement("a"); a.href = url; a.download = ""; document.body.appendChild(a); a.click(); a.remove(); }

/* ---------------------------------------------------------------- authentification */
function authAlert(id, msg, kind = "") { const el = $(id); el.className = "alert " + kind; el.textContent = msg; el.classList.toggle("hidden", !msg); }
function showLogin(msg = "") {
  S.me = null; clearInterval(S.pollTimer);
  $("#app").classList.add("hidden"); $("#login").classList.remove("hidden");
  $("#loginForm").classList.remove("hidden"); $("#pwForm").classList.add("hidden");
  authAlert("#lerr", msg, "warn");
  const saved = localStorage.getItem("potetUser") || "";
  $("#lu").value = $("#lu").value || saved; $("#remember").checked = !!saved;
  ($("#lu").value ? $("#lp") : $("#lu")).focus();
}
function showPwForm() {
  $("#app").classList.add("hidden"); $("#login").classList.remove("hidden");
  $("#loginForm").classList.add("hidden"); $("#pwForm").classList.remove("hidden");
  authAlert("#pwerr", ""); $("#pwo").value = $("#lp").value || ""; $("#pwn").value = $("#pwc").value = "";
  pwCheck(); ($("#pwo").value ? $("#pwn") : $("#pwo")).focus();
}
$$("[data-eye]").forEach(b => b.onclick = () => { const i = $("#" + b.dataset.eye); i.type = i.type === "password" ? "text" : "password"; b.classList.toggle("on", i.type === "text"); i.focus(); });
["#lp", "#pwn"].forEach(id => $(id).addEventListener("keyup", e => $("#caps").classList.toggle("hidden", !(e.getModifierState && e.getModifierState("CapsLock")))));
$("#forgot").onclick = e => { e.preventDefault();
  modal("Mot de passe oublié", `<p>Pour des raisons de sécurité, la réinitialisation est effectuée par <b>l'administrateur de la licence DRANEF</b> (page « Comptes & sécurité »).</p>
    <p>Il vous communiquera un mot de passe provisoire ; vous choisirez votre mot de passe personnel à la connexion suivante.</p>
    <p class="muted">Compte administrateur bloqué : contactez l'assistance — ${esc(S.sys?.support_email || "")} · ${esc(S.sys?.support_tel || "")}.</p>`); };
$("#loginForm").onsubmit = async e => {
  e.preventDefault(); authAlert("#lerr", "");
  const u = $("#lu").value.trim(), p = $("#lp").value;
  if (!u || !p) return authAlert("#lerr", "Saisissez votre identifiant et votre mot de passe.");
  $("#lbtn").disabled = true; $("#lbtn .spin").classList.remove("hidden");
  try {
    const me = await api("POST", "/api/auth/login", {username: u, password: p});
    if ($("#remember").checked) localStorage.setItem("potetUser", u); else localStorage.removeItem("potetUser");
    if (me.must_change_password) return showPwForm();
    $("#lp").value = ""; boot();
  } catch (err) { authAlert("#lerr", err.message, err.status === 423 ? "warn" : ""); $("#lp").select(); }
  finally { $("#lbtn").disabled = false; $("#lbtn .spin").classList.add("hidden"); }
};
const PW_RULES = [["len", () => `${S.sys?.mdp_longueur_min || 10} caractères min.`, v => v.length >= (S.sys?.mdp_longueur_min || 10)],
  ["mix", () => "majuscule et minuscule", v => /[A-Z]/.test(v) && /[a-z]/.test(v)], ["num", () => "un chiffre", v => /\d/.test(v)],
  ["sym", () => "un symbole (recommandé)", v => /[^A-Za-z0-9]/.test(v)]];
function pwCheck() {
  const v = $("#pwn").value, ok = PW_RULES.map(r => r[2](v));
  $("#pwrules").innerHTML = PW_RULES.map((r, i) => `<li class="${ok[i] ? "ok" : ""}">${r[1]()}</li>`).join("");
  const sc = ok.filter(Boolean).length; $("#pwbar").style.width = sc * 25 + "%";
  $("#pwbar").style.background = ["#c2412d", "#c2412d", "#d99a0b", "#3a7360", "#2D594A"][sc];
}
$("#pwn").addEventListener("input", pwCheck);
$("#pwForm").onsubmit = async e => {
  e.preventDefault();
  if ($("#pwn").value !== $("#pwc").value) return authAlert("#pwerr", "La confirmation ne correspond pas au nouveau mot de passe.");
  try { await api("POST", "/api/me/password", {old: $("#pwo").value, new: $("#pwn").value});
    $("#lp").value = ""; toast("Mot de passe enregistré"); boot(); }
  catch (err) { authAlert("#pwerr", err.message); }
};
$("#pwCancel").onclick = async e => { e.preventDefault(); await api("POST", "/api/auth/logout").catch(() => {}); showLogin(); };
$("#logout").onclick = async () => { await api("POST", "/api/auth/logout"); location.hash = ""; showLogin("Vous êtes déconnecté."); };

async function boot() {
  try { S.sys = await api("GET", "/api/system"); } catch {}
  if (S.sys) {
    $("#supMail").textContent = S.sys.support_email; $("#supTel").textContent = S.sys.support_tel;
    $("#appVer").textContent = `${S.sys.app} ${S.sys.version} — ${S.sys.reference}`; $("#navVer").textContent = `${S.sys.app} ${S.sys.version}`;
    $("#authRef").textContent = `Licence institutionnelle — ${S.sys.titulaire} · ${S.sys.reference}`;
  }
  try { S.me = await api("GET", "/api/me"); } catch { return showLogin(); }
  if (S.me.must_change_password) return showPwForm();
  $("#login").classList.add("hidden"); $("#app").classList.remove("hidden");
  $("#hUser").textContent = S.me.full_name || S.me.username; $("#hRole").textContent = ROLE[S.me.role] || S.me.role;
  $("#hAvatar").textContent = (S.me.full_name || S.me.username)[0].toUpperCase();
  const vendor = S.me.role === "fournisseur";
  $$("#nav a[data-route]").forEach(a => a.classList.toggle("hidden", vendor && !["support", "help", "license", "api"].includes(a.dataset.route)));
  await refreshLicense(); route();
}
async function refreshLicense() {
  S.lic = await api("GET", "/api/license");
  $("#hSolde").textContent = fmt(S.lic.solde_ha, 2);
  $("#hCredit").textContent = fmt0(S.lic.credit_initial_ha);
  $("#hBar").style.width = (100 - S.lic.taux_consommation) + "%";
  const pb = $("#phaseBanner");
  pb.className = "phase " + S.lic.phase; pb.classList.toggle("hidden", S.lic.phase === "active");
  pb.textContent = S.lic.phase === "consultation" ? `Licence échue — consultation et export jusqu'au ${new Date(S.lic.fin_consultation).toLocaleDateString("fr-FR")}`
    : S.lic.phase === "close" ? "Licence clôturée" : "";
}

/* ---------------------------------------------------------------- routeur */
window.addEventListener("hashchange", route);
function route() {
  if (!S.me) return;
  clearInterval(S.pollTimer);
  const h = location.hash.slice(1) || (S.me.role === "fournisseur" ? "support" : "dashboard");
  const [r, id] = h.split("/");
  $$("#nav a").forEach(a => a.classList.toggle("active", a.dataset.route === (r === "project" ? "projects" : r)));
  const main = $("#main"); main.className = ""; main.innerHTML = "";
  const v = ({dashboard: viewDashboard, projects: viewProjects, project: () => viewProject(+id), license: viewLicense,
    model: viewModel, users: viewUsers, support: viewSupport, api: viewApi, data: viewData, help: viewHelp}[r] || viewDashboard)(main);
  if (v && v.catch) v.catch(e => { main.innerHTML = `<div class="card empty">${esc(e.message)}</div>`; });
}
$$("#nav a[data-route]").forEach(a => a.onclick = () => location.hash = a.dataset.route);

/* ---------------------------------------------------------------- tableau de bord */
async function viewDashboard(m) {
  await refreshLicense();
  const [projects, jobs] = await Promise.all([api("GET", "/api/projects"), api("GET", "/api/jobs")]);
  const L = S.lic, nPot = projects.reduce((a, p) => a + p.n_potets, 0);
  m.innerHTML = `
  <div class="page-head"><div><h2>Tableau de bord</h2><p class="sub">${esc(L.titulaire)} — ${esc(L.reference)}</p></div>
    <div class="actions"><button class="btn" onclick="location.hash='projects'">Ouvrir les projets</button></div></div>
  <div class="grid g4">
    <div class="card kpi"><div class="l">Solde disponible</div><div class="v">${fmt(L.solde_ha, 2)} ha</div>
      <div class="gauge"><i style="width:${100 - L.taux_consommation}%"></i></div><div class="s">sur ${fmt0(L.credit_initial_ha)} ha de crédit initial</div></div>
    <div class="card kpi"><div class="l">Surface consommée</div><div class="v">${fmt(L.consomme_ha, 2)} ha</div><div class="s">${fmt(L.taux_consommation, 2)} % du crédit</div></div>
    <div class="card kpi"><div class="l">Potets détectés</div><div class="v">${fmt0(nPot)}</div><div class="s">${projects.length} projet(s)</div></div>
    <div class="card kpi"><div class="l">Validité de la licence</div><div class="v">${fmt0(L.jours_restants)} j</div>
      <div class="s">expire le ${new Date(L.expiration).toLocaleDateString("fr-FR")}</div></div>
  </div>
  <div class="grid g2" style="margin-top:16px">
    <div class="card"><h3>Derniers traitements</h3>${jobs.length ? `<table class="t"><tr><th>#</th><th>Projet</th><th>Statut</th><th class=num>Analysé</th><th class=num>Décompté</th><th class=num>Potets</th></tr>
      ${jobs.slice(0, 8).map(j => `<tr><td>${j.id}</td><td>${esc((projects.find(p => p.id === j.project_id) || {}).name)}</td><td>${statusBadge(j)}</td>
      <td class=num>${fmt(j.analyse_ha, 3)} ha</td><td class=num>${fmt(j.decompte_ha, 3)} ha</td><td class=num>${fmt0(j.n_detections)}</td></tr>`).join("")}</table>` : `<div class="empty">Aucun traitement pour l'instant.</div>`}</div>
    <div class="card"><h3>Projets</h3>${projects.length ? `<table class="t"><tr><th>Projet</th><th class=num>Images</th><th class=num>Parcelles</th><th class=num>Potets</th></tr>
      ${projects.slice(0, 8).map(p => `<tr style="cursor:pointer" onclick="location.hash='project/${p.id}'"><td><b>${esc(p.name)}</b><div class="muted" style="font-size:12px">${esc(p.province)}</div></td>
      <td class=num>${p.n_images}</td><td class=num>${p.n_zones}</td><td class=num>${fmt0(p.n_potets)}</td></tr>`).join("")}</table>` : `<div class="empty">Créez votre premier projet.</div>`}</div>
  </div>`;
}
function statusBadge(j) {
  const m = {en_attente: ["info", "En attente"], en_cours: ["warn", `En cours ${fmt(j.progress, 0)} %`], termine: ["ok", "Terminé"], echec: ["err", "Échec"]}[j.status];
  return `<span class="badge ${m[0]}">${m[1]}</span>`;
}

/* ---------------------------------------------------------------- projets */
async function viewProjects(m) {
  const ps = await api("GET", "/api/projects");
  m.innerHTML = `<div class="page-head"><div><h2>Projets</h2><p class="sub">Un projet regroupe les orthophotographies, les parcelles et les résultats d'un chantier.</p></div>
    <div class="actions"><button class="btn" id="np">+ Nouveau projet</button></div></div>
    <div class="grid g3">${ps.map(p => `<div class="card" style="cursor:pointer" onclick="location.hash='project/${p.id}'">
      <h3>${esc(p.name)}</h3><div class="muted" style="margin:-8px 0 10px">${esc(p.province || "")} ${esc(p.description || "")}</div>
      <div class="row" style="gap:16px"><div><b>${p.n_images}</b> <span class="muted">image(s)</span></div><div><b>${p.n_zones}</b> <span class="muted">parcelle(s)</span></div>
      <div><b>${fmt0(p.n_potets)}</b> <span class="muted">potets</span></div></div>
      <div class="muted" style="font-size:12px;margin-top:8px">Crédit consommé : ${fmt(p.consomme_ha, 3)} ha</div></div>`).join("") || `<div class="card empty">Aucun projet.</div>`}</div>`;
  $("#np").onclick = () => modal("Nouveau projet", `
    <div class="field"><label>Nom du projet</label><input id="pn" placeholder="Reboisement Aïn Lehjar 2026"></div>
    <div class="field"><label>Province / commune</label><input id="pv" placeholder="Taourirt"></div>
    <div class="field"><label>Description</label><textarea id="pd" rows="2"></textarea></div>`,
    async bg => {
      const p = await api("POST", "/api/projects", {name: $("#pn", bg).value || "Projet", province: $("#pv", bg).value, description: $("#pd", bg).value});
      location.hash = "project/" + p.id;
    }, "Créer");
}

/* ---------------------------------------------------------------- vue projet (carte) */
let map, imgLayer, zoneLayer, detLayer, drawLayer, osm, sat, canvasR;
async function viewProject(pid) {
  const m = $("#main"); m.className = "full";
  m.innerHTML = `<div class="project">
    <div class="side"><div class="side-head"><div class="back" onclick="location.hash='projects'">← Projets</div><h2 id="pTitle">…</h2></div>
      <div class="tabs" id="tabs">
        <a data-t="data">Données</a><a data-t="run">Traitement</a><a data-t="res">Résultats</a>
        <a data-t="qc">Contrôle</a><a data-t="exp">Exports</a><a data-t="perf">Essais</a></div>
      <div class="side-body" id="sb"></div></div>
    <div class="mapwrap"><div id="map"></div>
      <div class="maptools" id="tools">
        <button class="btn ghost small" data-m="zone" title="Dessiner une zone d'intérêt">✎ Zone</button>
        <button class="btn ghost small" data-m="add" title="Ajouter un potet (clic)">＋ Potet</button>
        <button class="btn ghost small" data-m="addpoly" title="Ajouter un potet en dessinant son contour">⬠ Contour</button>
        <button class="btn ghost small" id="fit">⤢ Ajuster</button>
        <select id="colorBy" class="btn ghost small"><option value="validation">Couleur : statut</option><option value="score">Couleur : confiance</option></select>
        <div class="btn ghost small slider" style="width:250px">Confiance ≥ <input type="range" id="smin" min="0" max="1" step="0.05" value="0"><b id="sminv">0</b></div>
      </div>
      <div class="legend" id="legend"></div>
      <div class="inspector hidden" id="insp"></div>
      <div class="hint hidden" id="hint"></div></div></div>`;
  S.project = await api("GET", `/api/projects/${pid}`);
  $("#pTitle").textContent = S.project.name;
  if (!S.image || !S.project.images.find(i => i.id === S.image.id)) S.image = S.project.images[S.project.images.length - 1] || null;
  S.zonesSel = new Set(S.project.zones.map(z => z.id)); S.sel = null;
  initMap();
  $$("#tabs a").forEach(a => a.onclick = () => { S.tab = a.dataset.t; renderTab(); });
  $$("#tools [data-m]").forEach(b => b.onclick = () => setMode(S.mode === b.dataset.m ? null : b.dataset.m));
  $("#fit").onclick = fitAll;
  $("#colorBy").value = S.colorBy;
  $("#colorBy").onchange = e => { S.colorBy = e.target.value; styleDets(); legend(); };
  $("#smin").value = S.scoreMin; $("#sminv").textContent = S.scoreMin;
  $("#smin").oninput = e => { S.scoreMin = +e.target.value; $("#sminv").textContent = S.scoreMin; styleDets(); };
  legend(); renderImage(); renderZones(); await loadDets(); fitAll(); renderTab();
}
function initMap() {
  if (map) { map.remove(); map = null; }
  canvasR = L.canvas({padding: 0.3, tolerance: 4});
  map = L.map("map", {maxZoom: 24, zoomControl: true, preferCanvas: true, doubleClickZoom: true}).setView([34.55, -2.07], 15);
  osm = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {maxZoom: 24, maxNativeZoom: 19, attribution: "© OpenStreetMap"});
  sat = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {maxZoom: 24, maxNativeZoom: 17, attribution: "Esri"});
  sat.addTo(map);
  zoneLayer = L.featureGroup().addTo(map); detLayer = L.featureGroup().addTo(map); drawLayer = L.featureGroup().addTo(map);
  L.control.layers({"Imagerie satellite": sat, "OpenStreetMap": osm, "Aucun fond": L.layerGroup()}, {"Parcelles": zoneLayer, "Potets": detLayer}, {position: "bottomright"}).addTo(map);
  L.control.scale({imperial: false}).addTo(map);
  map.on("click", onMapClick); map.on("dblclick", onMapDbl); map.on("mousemove", onMapMove);
  map.on("moveend", () => { if (S.viewport) loadViewport().catch(() => {}); });
  document.onkeydown = onKey;
}
function renderImage() {
  if (imgLayer) { map.removeLayer(imgLayer); imgLayer = null; }
  if (!S.image) return;
  imgLayer = L.tileLayer(`/tiles/${S.image.id}/{z}/{x}/{y}.png`, {maxZoom: 24, maxNativeZoom: 24, tileSize: 256, zIndex: 5,
    bounds: L.latLngBounds([S.image.bounds[1], S.image.bounds[0]], [S.image.bounds[3], S.image.bounds[2]])}).addTo(map);
}
function renderZones() {
  zoneLayer.clearLayers();
  S.project.zones.forEach(z => {
    const sel = S.zonesSel.has(z.id);
    L.geoJSON(z.geometry, {style: {color: z.validated ? "#2fbf5b" : "#ffffff", weight: sel ? 2.5 : 1.2, dashArray: sel ? null : "6 6", fillOpacity: 0, interactive: false}})
      .bindTooltip(`${esc(z.parcel_id)} — ${fmt(z.area_ha, 2)} ha${z.validated ? " ✓" : ""}`, {sticky: true}).addTo(zoneLayer);
    const c = L.geoJSON(z.geometry).getBounds().getNorthWest();
    L.marker(c, {icon: L.divIcon({className: "", html: `<div style="background:#1d2a22cc;color:#fff;padding:2px 7px;border-radius:5px;font-size:11.5px;white-space:nowrap;transform:translate(4px,4px)">${esc(z.parcel_id)}${z.validated ? " ✓" : ""}</div>`}), interactive: false}).addTo(zoneLayer);
  });
}
function fitAll() {
  let b = null;
  if (S.image) b = L.latLngBounds([S.image.bounds[1], S.image.bounds[0]], [S.image.bounds[3], S.image.bounds[2]]);
  else if (zoneLayer.getLayers().length) b = zoneLayer.getBounds();
  if (b) map.fitBounds(b, {padding: [20, 20]});
}

/* détections */
let detIndex = {};
const FULL_LIMIT = 30000, VIEW_MIN_ZOOM = 18;
S.viewport = false;
async function loadDets() {
  detLayer.clearLayers(); detIndex = {}; S.viewport = false; zoomHint(false);
  if (!S.image) return;
  const fc = await api("GET", `/api/projects/${S.project.id}/detections?image_id=${S.image.id}&limit=${FULL_LIMIT}`);
  if (fc.tronque) { S.viewport = true; return loadViewport(); }
  fc.features.forEach(addDetFeature);
  styleDets();
}
let vpSeq = 0;
async function loadViewport() {
  if (!S.viewport || !map || !S.image) return;
  if (map.getZoom() < VIEW_MIN_ZOOM) { detLayer.clearLayers(); detIndex = {}; zoomHint(true); return; }
  zoomHint(false);
  const b = map.getBounds().pad(0.25), seq = ++vpSeq;
  const fc = await api("GET", `/api/projects/${S.project.id}/detections?image_id=${S.image.id}&bbox=${b.getWest()},${b.getSouth()},${b.getEast()},${b.getNorth()}`);
  if (seq !== vpSeq) return;
  const keep = new Set(fc.features.map(f => f.properties.uid));
  Object.keys(detIndex).forEach(u => { if (!keep.has(u) && u !== S.sel) { detLayer.removeLayer(detIndex[u]); delete detIndex[u]; } });
  fc.features.forEach(f => { if (!detIndex[f.properties.uid]) addDetFeature(f); });
  styleDets();
}
function zoomHint(on) {
  let el = $("#zoomHint");
  if (!el && on) { el = document.createElement("div"); el.id = "zoomHint"; el.className = "zoom-hint"; $(".mapwrap").appendChild(el); }
  if (el) { el.textContent = "Grand volume de potets : zoomez pour les afficher (totaux dans l'onglet Résultats)"; el.classList.toggle("hidden", !on); }
}
function addDetFeature(f) {
  const lyr = L.geoJSON(f, {renderer: canvasR}).getLayers()[0];
  lyr.feature = f; lyr.on("click", e => { if (S.mode) return; L.DomEvent.stopPropagation(e); select(f.properties.uid); });
  detLayer.addLayer(lyr); detIndex[f.properties.uid] = lyr;
}
function scoreColor(s) { return s >= .8 ? "#ffd60a" : s >= .6 ? "#ff9f1c" : "#ff4d6d"; }
function detStyle(p) {
  let c;
  if (S.colorBy === "score") c = p.source === "manuel" ? "#4cc9f0" : scoreColor(p.score);
  else c = p.validation === "valide" ? (p.source === "manuel" ? "#4cc9f0" : "#38e07b") : p.validation === "rejete" ? "#ff4d6d" : "#ffd60a";
  const sel = S.sel === p.uid;
  return {color: sel ? "#ffffff" : c, weight: sel ? 3 : 1.6, fillColor: c, fillOpacity: sel ? .45 : .22};
}
function styleDets() {
  Object.values(detIndex).forEach(l => {
    const p = l.feature.properties;
    if (p.score < S.scoreMin && p.source !== "manuel") { l.setStyle({opacity: 0, fillOpacity: 0}); l.options.interactive = false; }
    else { l.setStyle({...detStyle(p), opacity: 1}); l.options.interactive = true; }
  });
}
function legend() {
  $("#legend").innerHTML = S.colorBy === "score"
    ? `<b>Confiance</b><br><i style="background:#ffd60a"></i>≥ 0,8 <i style="background:#ff9f1c;margin-left:8px"></i>0,6–0,8 <i style="background:#ff4d6d;margin-left:8px"></i>&lt; 0,6 <i style="background:#4cc9f0;margin-left:8px"></i>manuel`
    : `<b>Statut</b><br><i style="background:#ffd60a"></i>À valider <i style="background:#38e07b;margin-left:8px"></i>Validé <i style="background:#ff4d6d;margin-left:8px"></i>Rejeté <i style="background:#4cc9f0;margin-left:8px"></i>Ajout manuel`;
}
function select(uid) {
  const prev = S.sel; S.sel = uid;
  [prev, uid].forEach(u => u && detIndex[u] && detIndex[u].setStyle(detStyle(detIndex[u].feature.properties)));
  if (uid && detIndex[uid]) detIndex[uid].bringToFront();
  renderInspector();
}
function renderInspector() {
  const el = $("#insp");
  if (!S.sel || !detIndex[S.sel]) { el.classList.add("hidden"); return; }
  const p = detIndex[S.sel].feature.properties;
  el.classList.remove("hidden");
  el.innerHTML = `<h4>Potet ${esc(p.uid)}</h4><div class="kv">
    <span>Parcelle</span><b>${esc(p.id_parcelle)}</b><span>Confiance</span><b>${fmt(p.score, 3)}</b>
    <span>Statut</span><b>${({valide: "Validé", non_valide: "À valider", rejete: "Rejeté"})[p.validation]}</b>
    <span>Origine</span><span>${p.source === "manuel" ? "Ajout manuel" : "Modèle"}${p.modified ? " · contour corrigé" : ""}</span>
    <span>Surface</span><span>${fmt(p.area_m2, 3)} m²</span><span>Coordonnées</span><span class="mono">${p.lat.toFixed(6)}, ${p.lon.toFixed(6)}</span>
    <span>Acquisition</span><span>${esc(p.acquisition_date)}</span><span>Modèle</span><span>${esc(p.model_version)}</span></div>
    <div class="row" style="flex-wrap:wrap;gap:6px">
      <button class="btn small" data-a="valide">✓ Valider (V)</button><button class="btn ghost small" data-a="rejete">✗ Rejeter (R)</button>
      <button class="btn ghost small" data-a="redraw">✎ Corriger le contour</button>
      ${p.source === "auto" ? `<button class="btn ghost small" data-a="restore">↺ Contour initial</button>` : ""}
      <button class="btn danger small" data-a="del">Supprimer (Suppr)</button>
      <button class="btn ghost small" data-a="close">Fermer</button></div>`;
  $$("[data-a]", el).forEach(b => b.onclick = () => detAction(b.dataset.a));
}
async function detAction(a) {
  const uid = S.sel; if (!uid) return;
  try {
    if (a === "close") return select(null);
    if (a === "valide" || a === "rejete") replaceDet(await api("PUT", `/api/detections/${uid}`, {validation: a}));
    if (a === "del") { await api("DELETE", `/api/detections/${uid}`); detLayer.removeLayer(detIndex[uid]); delete detIndex[uid]; S.sel = null; renderInspector(); toast("Détection supprimée (récupérable dans l'historique)"); }
    if (a === "restore") replaceDet(await api("POST", `/api/detections/${uid}/restore`));
    if (a === "redraw") setMode("redraw");
    if (S.tab === "res" || S.tab === "qc") renderTab();
  } catch (e) { fail(e); }
}
function replaceDet(f) {
  const uid = f.properties.uid;
  if (detIndex[uid]) detLayer.removeLayer(detIndex[uid]);
  addDetFeature(f); styleDets(); select(uid);
}

/* outils de dessin */
let drawPts = [], drawLine = null, rubber = null;
function setMode(mode) {
  if ((mode === "add" || mode === "addpoly") && !S.image) return toast("Importez d'abord une orthophoto", true);
  S.mode = mode; drawPts = []; drawLayer.clearLayers(); drawLine = rubber = null;
  $$("#tools [data-m]").forEach(b => b.classList.toggle("on", b.dataset.m === mode));
  map.doubleClickZoom[mode ? "disable" : "enable"]();
  $("#map").style.cursor = mode ? "crosshair" : "";
  const hints = {zone: "Cliquez pour placer les sommets de la zone · double-clic pour terminer · Échap pour annuler",
    add: "Cliquez au centre d'un potet manqué pour l'ajouter · Échap pour terminer",
    addpoly: "Dessinez le contour du potet · double-clic pour terminer · Échap pour annuler",
    redraw: "Redessinez le contour du potet sélectionné · double-clic pour terminer"};
  $("#hint").classList.toggle("hidden", !mode); $("#hint").textContent = hints[mode] || "";
}
function onKey(e) {
  if (e.target.matches("input,textarea,select")) return;
  if (e.key === "Escape") { if (S.mode) setMode(null); else select(null); }
  if (!S.sel || S.mode) return;
  if (e.key === "v" || e.key === "V") detAction("valide");
  if (e.key === "r" || e.key === "R") detAction("rejete");
  if (e.key === "Delete" || e.key === "Backspace") detAction("del");
}
function zoneAt(latlng) {
  const pt = [latlng.lng, latlng.lat];
  return S.project.zones.find(z => pointInGeom(pt, z.geometry));
}
function pointInGeom(pt, g) {
  const polys = g.type === "Polygon" ? [g.coordinates] : g.coordinates;
  return polys.some(rings => inRing(pt, rings[0]) && !rings.slice(1).some(r => inRing(pt, r)));
}
function inRing([x, y], ring) {
  let ins = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i], [xj, yj] = ring[j];
    if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) ins = !ins;
  }
  return ins;
}
function circlePoly(latlng, diam) {
  const r = diam / 2, n = 24, mLat = 111320, mLon = 111320 * Math.cos(latlng.lat * Math.PI / 180), ring = [];
  for (let i = 0; i < n; i++) { const a = 2 * Math.PI * i / n; ring.push([latlng.lng + r * Math.cos(a) / mLon, latlng.lat + r * Math.sin(a) / mLat]); }
  ring.push(ring[0]); return {type: "Polygon", coordinates: [ring]};
}
async function onMapClick(e) {
  if (!S.mode) { select(null); return; }
  if (S.mode === "add") {
    const z = zoneAt(e.latlng); if (!z) return toast("Cliquez à l'intérieur d'une parcelle", true);
    try {
      const f = await api("POST", "/api/detections", {image_id: S.image.id, zone_id: z.id, geometry: circlePoly(e.latlng, +(localStorage.potetDiam || 0.65))});
      addDetFeature(f); styleDets(); toast("Potet ajouté");
    } catch (err) { fail(err); }
    return;
  }
  drawPts.push(e.latlng);
  if (!drawLine) drawLine = L.polyline(drawPts, {color: "#ffd60a", weight: 2}).addTo(drawLayer); else drawLine.setLatLngs(drawPts);
  L.circleMarker(e.latlng, {radius: 3, color: "#ffd60a"}).addTo(drawLayer);
}
function onMapMove(e) {
  if (!S.mode || !drawPts.length || S.mode === "add") return;
  if (!rubber) rubber = L.polyline([], {color: "#ffd60a", dashArray: "4 4", weight: 1.5}).addTo(drawLayer);
  rubber.setLatLngs([drawPts[drawPts.length - 1], e.latlng, drawPts[0]]);
}
async function onMapDbl() {
  if (!S.mode || S.mode === "add") return;
  const pts = drawPts.filter((p, i) => i === 0 || !p.equals(drawPts[i - 1]));
  if (pts.length < 3) return toast("Au moins 3 sommets", true);
  const ring = pts.map(p => [p.lng, p.lat]); ring.push(ring[0]);
  const geom = {type: "Polygon", coordinates: [ring]}, mode = S.mode;
  setMode(null);
  try {
    if (mode === "zone") {
      modal("Nouvelle zone d'intérêt", `<div class="field"><label>Identifiant de la parcelle</label><input id="zn" value="P-${String(S.project.zones.length + 1).padStart(2, "0")}"></div>`,
        async bg => { const z = await api("POST", `/api/projects/${S.project.id}/zones`, {name: $("#zn", bg).value, geometry: geom});
          S.project.zones.push(z); S.zonesSel.add(z.id); renderZones(); renderTab(); toast(`Zone ${z.parcel_id} créée (${fmt(z.area_ha, 3)} ha)`); }, "Créer");
    } else if (mode === "addpoly") {
      const z = zoneAt(L.latLng(ring[0][1], ring[0][0])); if (!z) return toast("Le contour doit être dans une parcelle", true);
      addDetFeature(await api("POST", "/api/detections", {image_id: S.image.id, zone_id: z.id, geometry: geom})); styleDets(); toast("Potet ajouté");
    } else if (mode === "redraw" && S.sel) {
      replaceDet(await api("PUT", `/api/detections/${S.sel}`, {geometry: geom})); toast("Contour corrigé (contour initial conservé)");
    }
  } catch (e) { fail(e); }
}

/* onglets */
function renderTab() {
  $$("#tabs a").forEach(a => a.classList.toggle("active", a.dataset.t === S.tab));
  clearInterval(S.pollTimer);
  ({data: tabData, run: tabRun, res: tabRes, qc: tabQC, exp: tabExp, perf: tabPerf}[S.tab])($("#sb"));
}
function imageSelect(id = "imgSel") {
  return `<div class="field"><label>Orthophotographie</label><select id="${id}">${S.project.images.map(i =>
    `<option value="${i.id}" ${S.image && S.image.id === i.id ? "selected" : ""}>${esc(i.filename)} — ${esc(i.acquisition_date)}</option>`).join("")}</select></div>`;
}
function bindImageSelect(el, after) {
  const s = $("#imgSel", el); if (!s) return;
  s.onchange = async () => { S.image = S.project.images.find(i => i.id === +s.value); renderImage(); await loadDets(); select(null); after && after(); };
}
async function reloadProject() {
  S.project = await api("GET", `/api/projects/${S.project.id}`);
  if (S.image) S.image = S.project.images.find(i => i.id === S.image.id) || S.project.images[0] || null;
  renderZones();
}

function tabData(el) {
  const P = S.project;
  el.innerHTML = `
    <div class="row" style="justify-content:space-between"><h3 style="margin:0">Orthophotographies</h3>
      <label class="btn small">Importer<input type="file" id="upImg" accept=".tif,.tiff,.jp2,.img" hidden></label></div>
    <p class="muted" style="font-size:12px;margin:4px 0 10px">GeoTIFF / COG (recommandé), JPEG2000, ERDAS IMG — géoréférencés, GSD ≤ 2 cm/pixel. Jusqu'à 20 Go par fichier.</p>
    <div id="upProg"></div>
    ${P.images.map(i => `<div class="item ${S.image && S.image.id === i.id ? "sel" : ""}" data-img="${i.id}">
      <div class="t1">${esc(i.filename)} ${i.conforme_gsd ? `<span class="badge ok">GSD ${fmt(i.gsd_cm, 2)} cm</span>` : `<span class="badge warn">GSD ${fmt(i.gsd_cm, 2)} cm &gt; 2</span>`}</div>
      <div class="t2">Acquisition ${esc(i.acquisition_date)} · ${fmt(i.footprint_ha, 3)} ha · ${fmt0(i.width)}×${fmt0(i.height)} px · ${fmt(i.size_mb, 0)} Mo · ${esc(i.crs)}</div></div>`).join("") || `<div class="empty">Aucune image.</div>`}
    <div class="row" style="justify-content:space-between;margin-top:18px"><h3 style="margin:0">Zones d'intérêt / parcelles</h3>
      <div class="row"><button class="btn ghost small" id="drawZ">✎ Dessiner</button>
      <label class="btn small">Importer<input type="file" id="upZ" accept=".geojson,.json,.kml,.zip" hidden></label></div></div>
    <p class="muted" style="font-size:12px;margin:4px 0 10px">Import des limites de parcelles : GeoJSON, KML ou Shapefile zippé (.shp, .shx, .dbf, .prj).</p>
    ${P.zones.map(z => `<div class="item" data-z="${z.id}"><div class="t1">${esc(z.parcel_id)} ${z.validated ? `<span class="badge ok">validée</span>` : ""}
      <span style="margin-left:auto" class="muted">${fmt(z.area_ha, 3)} ha</span></div>
      <div class="t2">${z.source === "import" ? "Importée" : "Dessinée"} · ${fmt0(z.n_potets)} potets (toutes acquisitions)
      <a style="float:right;color:var(--red)" data-delz="${z.id}">supprimer</a></div></div>`).join("") || `<div class="empty">Aucune zone.</div>`}`;
  $$("[data-img]", el).forEach(d => d.onclick = async () => { S.image = P.images.find(i => i.id === +d.dataset.img); renderImage(); await loadDets(); fitAll(); renderTab(); });
  $$("[data-z]", el).forEach(d => d.onclick = e => { if (e.target.dataset.delz) return; const z = P.zones.find(z => z.id === +d.dataset.z); map.fitBounds(L.geoJSON(z.geometry).getBounds()); });
  $$("[data-delz]", el).forEach(a => a.onclick = async () => { if (!confirm("Supprimer cette zone et ses résultats ?")) return; await api("DELETE", `/api/zones/${a.dataset.delz}`); await reloadProject(); await loadDets(); renderTab(); });
  $("#drawZ", el).onclick = () => setMode("zone");
  $("#upZ", el).onchange = async e => {
    const fd = new FormData(); fd.append("file", e.target.files[0]);
    try { const zs = await api("POST", `/api/projects/${P.id}/zones/import`, fd, true); toast(`${zs.length} parcelle(s) importée(s)`);
      await reloadProject(); zs.forEach(z => S.zonesSel.add(z.id)); renderZones(); renderTab(); map.fitBounds(zoneLayer.getBounds()); } catch (err) { fail(err); }
  };
  $("#upImg", el).onchange = e => uploadImage(e.target.files[0]);
}
function uploadImage(file) {
  const fd = new FormData(); fd.append("file", file);
  const xhr = new XMLHttpRequest(); xhr.open("POST", `/api/projects/${S.project.id}/images`); xhr.setRequestHeader("X-Requested-With", "PotetVision");
  const pr = $("#upProg");
  pr.innerHTML = `<div class="item"><div class="t1">${esc(file.name)}</div><div class="progress"><i id="upBar" style="width:0"></i></div><div class="t2" id="upTxt">Transfert…</div></div>`;
  xhr.upload.onprogress = e => { const p = e.loaded / e.total * 100; $("#upBar").style.width = p + "%"; $("#upTxt").textContent = p < 100 ? `Transfert ${fmt(p, 0)} %` : "Contrôle du géoréférencement et création des pyramides…"; };
  xhr.onload = async () => {
    if (xhr.status >= 300) { pr.innerHTML = ""; return toast(JSON.parse(xhr.responseText).detail || "Erreur", true); }
    const img = JSON.parse(xhr.responseText); toast(`Image importée : ${fmt(img.footprint_ha, 3)} ha, GSD ${fmt(img.gsd_cm, 2)} cm`);
    await reloadProject(); S.image = S.project.images.find(i => i.id === img.id); renderImage(); await loadDets(); fitAll(); renderTab();
  };
  xhr.onerror = () => toast("Échec du transfert", true);
  xhr.send(fd);
}

async function tabRun(el) {
  const P = S.project;
  if (!P.images.length || !P.zones.length) { el.innerHTML = `<div class="empty">Importez une orthophoto et définissez au moins une zone d'intérêt.</div>`; return; }
  el.innerHTML = `<h3 style="margin-top:0">Lancer une détection</h3>${imageSelect()}
    <div class="field"><label>Zones à analyser</label>${P.zones.map(z => `<label class="row" style="padding:3px 0"><input type="checkbox" data-zc="${z.id}" ${S.zonesSel.has(z.id) ? "checked" : ""}>
      ${esc(z.parcel_id)} <span class="muted">(${fmt(z.area_ha, 3)} ha)</span></label>`).join("")}</div>
    <div id="est" class="card" style="padding:10px 12px;box-shadow:none"></div>
    <button class="btn" id="go" style="width:100%;margin-top:10px">▶ Lancer la détection</button>
    <p class="muted" style="font-size:12px">Les relances sur la même image et les mêmes emprises ne consomment pas de crédit. Une nouvelle acquisition (autre date) constitue un nouveau traitement.</p>
    <h3>Traitements du projet</h3><div id="jobs"></div>`;
  bindImageSelect(el, estimate);
  $$("[data-zc]", el).forEach(c => c.onchange = () => { c.checked ? S.zonesSel.add(+c.dataset.zc) : S.zonesSel.delete(+c.dataset.zc); renderZones(); estimate(); });
  $("#go", el).onclick = async () => {
    try { const j = await api("POST", "/api/jobs", {image_id: S.image.id, zone_ids: [...S.zonesSel]}); toast(`Traitement #${j.id} lancé — ${fmt(j.decompte_ha, 4)} ha décomptés`); await refreshLicense(); estimate(); pollJobs(); }
    catch (e) { fail(e); }
  };
  estimate(); pollJobs();
}
async function estimate() {
  const el = $("#est"); if (!el) return;
  if (!S.zonesSel.size) { el.innerHTML = `<span class="muted">Sélectionnez au moins une zone.</span>`; return; }
  try {
    const e = await api("POST", "/api/jobs/estimate", {image_id: S.image.id, zone_ids: [...S.zonesSel]});
    el.innerHTML = `<div class="res-metric" style="margin:0"><div><b>${fmt(e.analyse_ha, 4)} ha</b><span>surface analysée</span></div>
      <div><b style="color:${e.a_decompter_ha > 0 ? "var(--amber)" : "var(--green)"}">${fmt(e.a_decompter_ha, 4)} ha</b><span>à décompter du crédit</span></div>
      <div><b>${fmt(e.deja_decompte_ha, 4)} ha</b><span>déjà décomptés (gratuit)</span></div><div><b>${fmt(e.solde_apres_ha, 2)} ha</b><span>solde après traitement</span></div></div>`;
  } catch (err) { el.innerHTML = `<span class="badge err">${esc(err.message)}</span>`; }
}
async function pollJobs() {
  const draw = async () => {
    const el = $("#jobs"); if (!el) return clearInterval(S.pollTimer);
    const jobs = await api("GET", `/api/jobs?project_id=${S.project.id}`);
    el.innerHTML = jobs.map(j => { const im = S.project.images.find(i => i.id === j.image_id) || {};
      const zn = j.zone_ids.map(id => (S.project.zones.find(z => z.id === id) || {}).parcel_id).join(", ");
      return `<div class="item"><div class="t1">#${j.id} ${statusBadge(j)}<span style="margin-left:auto" class="muted">${new Date(j.created_at).toLocaleString("fr-FR")}</span></div>
      <div class="t2">${esc(im.filename)} · ${esc(zn)}<br>Analysé ${fmt(j.analyse_ha, 4)} ha · décompté ${fmt(j.decompte_ha, 4)} ha · ${esc(j.model_version)}
      ${j.status === "termine" ? `<br><b>${fmt0(j.n_detections)} potets</b> en ${fmt(j.duree_s, 1)} s` : ""}${j.status === "echec" ? `<br><span style="color:var(--red)">${esc(j.message)}</span>` : ""}</div>
      ${j.status === "en_cours" || j.status === "en_attente" ? `<div class="progress"><i style="width:${j.progress}%"></i></div>` : ""}</div>`; }).join("") || `<div class="empty">Aucun traitement.</div>`;
    const running = jobs.some(j => j.status === "en_cours" || j.status === "en_attente");
    if (!running) { clearInterval(S.pollTimer); S.pollTimer = null; }
    if (S._wasRunning && !running) { await reloadProject(); await loadDets(); await refreshLicense(); toast("Traitement terminé"); }
    S._wasRunning = running;
  };
  clearInterval(S.pollTimer); await draw(); S.pollTimer = setInterval(draw, 1500);
}

async function tabRes(el) {
  if (!S.image) { el.innerHTML = `<div class="empty">Aucune image.</div>`; return; }
  const st = await api("GET", `/api/projects/${S.project.id}/stats?image_id=${S.image.id}`);
  const tot = st.reduce((a, s) => a + s.nb_potets, 0), ha = st.reduce((a, s) => a + s.surface_ha, 0);
  el.innerHTML = `${imageSelect()}
    <div class="res-metric"><div><b>${fmt0(tot)}</b><span>potets détectés</span></div><div><b>${fmt(ha ? tot / ha : 0, 0)}</b><span>potets / ha (moyenne)</span></div></div>
    <table class="t"><tr><th>Parcelle</th><th class=num>Surface</th><th class=num>Potets</th><th class=num>/ha</th><th class=num>Validés</th><th></th></tr>
    ${st.map(s => `<tr><td><b>${esc(s.id_parcelle)}</b></td><td class=num>${fmt(s.surface_ha, 2)}</td><td class=num><b>${fmt0(s.nb_potets)}</b></td>
      <td class=num>${s.densite_ha == null ? "–" : fmt(s.densite_ha, 0)}</td><td class=num>${fmt0(s.valides)}</td>
      <td>${s.zone_validee ? `<span class="badge ok">✓</span>` : `<a class="btn ghost small" data-vz="${s.zone_id}">Valider</a>`}</td></tr>`).join("")}</table>
    <p class="muted" style="font-size:12px">« Valider » une parcelle valide toutes ses détections non encore traitées. Score moyen de confiance : ${st.filter(s => s.score_moyen).map(s => `${esc(s.id_parcelle)} ${fmt(s.score_moyen, 2)}`).join(" · ") || "–"}</p>`;
  bindImageSelect(el, () => tabRes(el));
  $$("[data-vz]", el).forEach(b => b.onclick = async () => {
    if (!confirm("Valider la parcelle et toutes ses détections non validées ?")) return;
    await api("POST", `/api/zones/${b.dataset.vz}/validate`); await reloadProject(); await loadDets(); tabRes(el); toast("Parcelle validée");
  });
}

async function tabQC(el) {
  const h = await api("GET", `/api/projects/${S.project.id}/history`);
  el.innerHTML = `<h3 style="margin-top:0">Contrôle qualité</h3>
    <ul class="muted" style="font-size:12.5px;padding-left:18px;line-height:1.7">
      <li>Cliquez sur un potet pour afficher son score et le <b>valider (V)</b>, le <b>rejeter (R)</b> ou le <b>supprimer (Suppr)</b>.</li>
      <li><b>＋ Potet</b> : ajout d'un potet omis d'un clic ; <b>⬠ Contour</b> : ajout avec contour dessiné.</li>
      <li><b>Corriger le contour</b> : le contour initial du modèle est toujours conservé et restaurable.</li>
      <li>Filtrez l'affichage par score de confiance avec le curseur en haut de la carte.</li></ul>
    <div class="field"><label>Diamètre d'un potet ajouté d'un clic (m)</label><input type="number" id="pdiam" step="0.05" min="0.2" max="2" value="${localStorage.potetDiam || 0.65}"></div>
    <div class="row" style="justify-content:space-between"><h3>Historique des modifications</h3><a class="btn ghost small" href="/api/projects/${S.project.id}/history?format=csv">Exporter (CSV)</a></div>
    ${h.length ? `<table class="t" style="font-size:12.5px"><tr><th>Date</th><th>Agent</th><th>Action</th><th>Potet</th></tr>${h.slice(0, 120).map(e =>
      `<tr><td>${esc(e.date.slice(5, 16))}</td><td>${esc(e.utilisateur)}</td><td>${esc(e.action)}${e.action === "validation" ? ` → ${esc(JSON.parse(e.apres))}` : ""}</td>
      <td class="mono">${e.potet === "*" ? esc(e.parcelle) : `<a href="#" data-goto="${esc(e.potet)}">${esc(e.potet)}</a>`}</td></tr>`).join("")}</table>` : `<div class="empty">Aucune modification.</div>`}`;
  $("#pdiam", el).onchange = e => localStorage.potetDiam = e.target.value;
  $$("[data-goto]", el).forEach(a => a.onclick = ev => { ev.preventDefault(); const l = detIndex[a.dataset.goto]; if (l) { map.fitBounds(l.getBounds(), {maxZoom: 22}); select(a.dataset.goto); } else toast("Détection non affichée (supprimée ou autre image)"); });
}

function tabExp(el) {
  const P = S.project;
  el.innerHTML = `<h3 style="margin-top:0">Exporter les résultats</h3>${imageSelect()}
    <div class="field"><label>Périmètre</label><select id="ez"><option value="">Toutes les parcelles</option>${P.zones.map(z => `<option value="${z.id}">${esc(z.parcel_id)}</option>`).join("")}</select></div>
    <div class="grid g2" style="gap:8px">
      <button class="btn" data-f="shp">Shapefile</button><button class="btn" data-f="geojson">GeoJSON</button>
      <button class="btn" data-f="kml">KML</button><button class="btn" data-f="csv">CSV</button></div>
    <p class="muted" style="font-size:12px;margin-top:12px">Chaque export est une archive ZIP contenant : les données (polygones des potets en WGS 84 / EPSG:4326), le système de coordonnées, le dictionnaire des champs et les totaux par parcelle. Le Shapefile inclut .shp, .shx, .dbf, .prj et .cpg. Lecture directe dans QGIS et ArcGIS.</p>
    <h3>Attributs exportés</h3><div class="muted" style="font-size:12.5px;line-height:1.7">id_unique · longitude · latitude · contour (géométrie) · score_confiance · id_parcelle · date_acquisition · version_modele · statut_validation · origine · contour_modifie · surface_m2</div>`;
  bindImageSelect(el);
  $$("[data-f]", el).forEach(b => b.onclick = () => {
    const z = $("#ez", el).value;
    download(`/api/projects/${P.id}/export?format=${b.dataset.f}${S.image ? `&image_id=${S.image.id}` : ""}${z ? `&zone_id=${z}` : ""}`);
  });
}

async function tabPerf(el) {
  const P = S.project, evs = await api("GET", `/api/projects/${P.id}/evaluations`);
  el.innerHTML = `<h3 style="margin-top:0">Essai de performance</h3>
    <p class="muted" style="font-size:12.5px">Comparaison des résultats <b>automatiques, avant correction manuelle</b>, avec des annotations de référence (polygones des potets). Appariement un-à-un avec IoU ≥ 0,50.</p>
    ${imageSelect()}
    <div class="field"><label>Parcelle de test</label><select id="pz">${P.zones.map(z => `<option value="${z.id}">${esc(z.parcel_id)}</option>`).join("")}</select></div>
    <div class="field"><label>Seuil IoU</label><input id="piou" type="number" step="0.05" min="0.1" max="0.95" value="0.5"></div>
    <label class="btn" style="display:block;text-align:center">Charger la référence (GeoJSON, KML, SHP)<input type="file" id="pref" hidden accept=".geojson,.json,.kml,.zip"></label>
    <div id="pres"></div><h3>Évaluations réalisées</h3>
    ${evs.length ? `<table class="t" style="font-size:12.5px"><tr><th>Parcelle</th><th class=num>Préc.</th><th class=num>Rappel</th><th class=num>Err. cpt</th><th class=num>IoU</th></tr>${evs.map(e => e.type === "parcelle_sans_potets"
      ? `<tr><td><a href="/evaluations/${e.id}/rapport" target="_blank">${esc(e.parcelle)}</a> <span class="badge info">témoin</span></td><td colspan=4 class=num>${e.fausses_detections} fausse(s) détection(s) · ${fmt(e.fausses_detections_par_ha, 1)}/ha</td></tr>`
      : `<tr><td><a href="/evaluations/${e.id}/rapport" target="_blank">${esc(e.parcelle)}</a></td><td class=num>${fmt(e.precision, 2)} %</td><td class=num>${fmt(e.rappel, 2)} %</td><td class=num>${fmt(e.erreur_comptage_pct, 2)} %</td><td class=num>${fmt(e.iou_moyen, 3)}</td></tr>`).join("")}</table>` : `<div class="empty">Aucune évaluation.</div>`}`;
  bindImageSelect(el);
  $("#pref", el).onchange = async e => {
    const fd = new FormData(); fd.append("file", e.target.files[0]); fd.append("zone_id", $("#pz", el).value);
    fd.append("image_id", S.image.id); fd.append("iou", $("#piou", el).value);
    try { const r = await api("POST", "/api/evaluations", fd, true); tabPerf(el).then(() => showEval(r)); } catch (err) { fail(err); }
  };
}
function showEval(r) {
  const el = $("#pres"); if (!el) return;
  const ok = b => b ? `<span class="badge ok">conforme</span>` : `<span class="badge err">non conforme</span>`;
  el.innerHTML = r.type === "parcelle_sans_potets"
    ? `<div class="card" style="margin-top:12px;box-shadow:none"><h3>${esc(r.parcelle)} — parcelle sans potets</h3><div class="res-metric"><div><b>${r.fausses_detections}</b><span>fausses détections</span></div><div><b>${fmt(r.fausses_detections_par_ha, 1)}</b><span>par hectare</span></div></div></div>`
    : `<div class="card" style="margin-top:12px;box-shadow:none"><h3>${esc(r.parcelle)} — ${fmt0(r.n_reference)} potets de référence</h3>
      <div class="res-metric"><div><b>${fmt(r.precision, 2)} %</b><span>précision (≥ 97 %) ${ok(r.conforme_precision)}</span></div>
      <div><b>${fmt(r.rappel, 2)} %</b><span>rappel (≥ 97 %) ${ok(r.conforme_rappel)}</span></div>
      <div><b>${fmt(r.erreur_comptage_pct, 2)} %</b><span>erreur de comptage (&lt; 3 %) ${ok(r.conforme_comptage)}</span></div>
      <div><b>${fmt(r.iou_moyen, 3)}</b><span>IoU moyen des contours (médian ${fmt(r.iou_median, 3)})</span></div></div>
      <div class="muted" style="font-size:12px">VP ${r.VP} · FP ${r.FP} · FN ${r.FN} · détectés ${r.n_detecte} · F1 ${fmt(r.f1, 2)} % · IoU ≥ ${r.seuil_iou}</div>
      <a class="btn ghost small" style="margin-top:8px" href="/evaluations/${r.id}/rapport" target="_blank">Rapport d'essai imprimable</a></div>`;
}

/* ---------------------------------------------------------------- licence */
async function viewLicense(m) {
  await refreshLicense();
  const L = S.lic, hist = await api("GET", "/api/license/consumption");
  const phase = {active: ["ok", "Active"], consultation: ["warn", "Échue — consultation et export"], close: ["err", "Clôturée"]}[L.phase];
  m.innerHTML = `<div class="page-head"><div><h2>Licence & crédit surfacique</h2><p class="sub">${esc(L.numero)} — ${esc(L.titulaire)} — ${esc(L.reference)}</p></div>
    <div class="actions"><a class="btn ghost" href="/licence/justificatif" target="_blank">Justificatif de licence</a>
    <a class="btn" href="/api/license/consumption?format=csv">Exporter l'historique (CSV)</a></div></div>
    <div class="grid g4">
      <div class="card kpi"><div class="l">Crédit initial</div><div class="v">${fmt0(L.credit_initial_ha)} ha</div><div class="s">hectares cumulés · <span class="badge ${phase[0]}">${phase[1]}</span></div></div>
      <div class="card kpi"><div class="l">Consommé</div><div class="v">${fmt(L.consomme_ha, 4)} ha</div><div class="s">${fmt(L.taux_consommation, 3)} %</div></div>
      <div class="card kpi"><div class="l">Solde disponible</div><div class="v" style="color:var(--green)">${fmt(L.solde_ha, 4)} ha</div><div class="gauge"><i style="width:${100 - L.taux_consommation}%"></i></div></div>
      <div class="card kpi"><div class="l">Échéance</div><div class="v">${new Date(L.expiration).toLocaleDateString("fr-FR")}</div><div class="s">activée le ${new Date(L.activation).toLocaleDateString("fr-FR")} · ${L.comptes_utilises}/${L.comptes_max} comptes</div></div>
    </div>
    <div class="grid g2" style="margin-top:16px;grid-template-columns:1fr 2fr">
      <div class="card"><h3>Consommation par projet</h3>${L.par_projet.length ? `<table class="t">${L.par_projet.map(p => `<tr><td>${esc(p.projet)}</td><td class=num><b>${fmt(p.consomme_ha, 4)} ha</b></td></tr>`).join("")}</table>` : `<div class="empty">–</div>`}
        <h3 style="margin-top:18px">Règles de décompte</h3><ul class="muted" style="font-size:12.5px;padding-left:18px;line-height:1.6;margin:0">
        <li>Emprise des zones effectivement analysées, sans double comptage des recouvrements.</li>
        <li>Essais, ajustements et relances sur les mêmes images et emprises : gratuits.</li>
        <li>Nouvelle acquisition (autre date) sur une même parcelle : nouveau décompte.</li>
        <li>Échec de traitement imputable à la plateforme : crédit rétabli automatiquement.</li>
        <li>Fin des nouveaux traitements à l'épuisement du crédit ou au ${new Date(L.expiration).toLocaleDateString("fr-FR")} ; consultation et export jusqu'au ${new Date(L.fin_consultation).toLocaleDateString("fr-FR")} au moins.</li></ul></div>
      <div class="card"><h3>Historique de consommation (par traitement)</h3>${hist.length ? `<table class="t" style="font-size:12.5px"><tr><th>Date</th><th>Projet</th><th>Trait.</th><th>Image</th><th>Type</th><th class=num>Hectares</th><th class=num>Solde</th><th>Agent</th></tr>
        ${hist.slice().reverse().map(h => `<tr><td>${esc(h.date)}</td><td>${esc(h.projet)}</td><td>#${h.traitement}</td><td>${esc((h.image || "").slice(0, 26))}</td>
        <td><span class="badge ${h.type === "traitement" ? "warn" : h.type === "retablissement" ? "info" : "ok"}">${esc(h.type.replace("_", " "))}</span></td>
        <td class=num>${fmt(h.hectares, 4)}</td><td class=num>${fmt(h.solde_apres_ha, 4)}</td><td>${esc(h.utilisateur)}</td></tr>`).join("")}</table>` : `<div class="empty">Aucune consommation.</div>`}</div></div>`;
}

/* ---------------------------------------------------------------- modèle */
async function viewModel(m) {
  const [ps, projects] = await Promise.all([api("GET", "/api/model/profiles"), api("GET", "/api/projects")]);
  const names = {diam_min_m: "Diamètre min. (m)", diam_max_m: "Diamètre max. (m)", sensibilite: "Sensibilité", score_min: "Score minimal",
    circularite_min: "Circularité min.", elongation_max: "Élongation max.", hysteresis: "Hystérésis", exclure_vegetation: "Exclure la végétation", tile_px: "Tuile (px)"};
  m.innerHTML = `<div class="page-head"><div><h2>Modèle d'IA</h2><p class="sub">Modèle de détection, segmentation et comptage opérationnel dès l'activation. Toute adaptation est facultative et traçable.</p></div>
    <div class="actions"><button class="btn" id="adapt">Adapter le modèle à partir des corrections</button></div></div>
    <div class="grid g2">${ps.map(p => `<div class="card"><h3>${esc(p.version)} ${p.is_active ? `<span class="badge ok">actif</span>` : `<button class="btn ghost small" data-act="${p.id}">Activer</button>`}</h3>
      <div class="muted" style="margin:-6px 0 10px">${esc(p.description)} <span style="font-size:12px">· ${esc(p.created_at.replace("T", " "))}</span></div>
      <table class="t" style="font-size:12.5px">${Object.entries(p.params).map(([k, v]) => `<tr><td>${names[k] || k}</td><td class=num>${esc(v)}</td></tr>`).join("")}</table></div>`).join("")}</div>
    <div class="grid g2" style="margin-top:16px">
    <div class="card"><h3>Fonctionnement</h3><p class="muted" style="line-height:1.7;margin:0">Traitement tuilé de l'orthophoto avec recouvrement · estimation du fond local du sol · segmentation des dépressions · exclusion de la végétation (indice ExG) ·
      filtrage géométrique (diamètre, circularité, élongation, compacité) · score de confiance par objet · <b>dédoublonnage aux bordures</b> (règle du cœur de tuile + suppression spatiale) · vectorisation des contours en coordonnées terrain.
      Chaque détection conserve la version du modèle qui l'a produite.</p></div>
    <div class="card"><h3>Jeu d'entraînement (annotations validées)</h3><p class="muted" style="margin-top:0">Exporte les tuiles d'image et les contours des parcelles <b>validées</b> (formats COCO et YOLO-seg), pour l'entraînement ou l'évaluation d'un réseau de segmentation. Usage interne DRANEF uniquement.</p>
      <div class="row"><select id="dsp" class="btn ghost" style="flex:1">${projects.map(p => `<option value="${p.id}">${esc(p.name)}</option>`).join("")}</select>
      <button class="btn" id="dsx" ${projects.length ? "" : "disabled"}>Exporter</button></div></div></div>`;
  $("#adapt").onclick = async () => { try { const r = await api("POST", "/api/model/adapt"); toast(`Version ${r.version} créée (non active)`); viewModel(m); } catch (e) { fail(e); } };
  $$("[data-act]").forEach(b => b.onclick = async () => { await api("POST", `/api/model/profiles/${b.dataset.act}/activate`); toast("Version activée pour les prochains traitements"); viewModel(m); });
  $("#dsx").onclick = async () => {
    const r = await fetch(`/api/projects/${$("#dsp").value}/training-dataset`, {credentials: "same-origin"});
    if (!r.ok) return fail(new Error((await r.json()).detail));
    toast(`${r.headers.get("X-Tuiles")} tuiles, ${r.headers.get("X-Annotations")} potets annotés`);
    const url = URL.createObjectURL(await r.blob()); const a = document.createElement("a"); a.href = url;
    a.download = (r.headers.get("content-disposition") || "").split("filename=")[1] || "jeu_entrainement.zip"; a.click(); URL.revokeObjectURL(url);
  };
}

/* ---------------------------------------------------------------- comptes & sécurité */
async function viewUsers(m, tab = "comptes") {
  const isAdmin = S.me.role === "administrateur";
  m.innerHTML = `<div class="page-head"><div><h2>Comptes & sécurité</h2><p class="sub">${S.lic.comptes_utilises} / ${S.lic.comptes_max} comptes nominatifs · utilisables simultanément · réaffectables sans frais par l'administrateur</p></div></div>
    <div class="tabs-inline"><a data-ut="comptes">Comptes</a><a data-ut="moi">Mon compte</a>${isAdmin ? `<a data-ut="journal">Journal de sécurité</a>` : ""}</div><div id="ub"></div>`;
  $$("[data-ut]").forEach(a => { a.classList.toggle("active", a.dataset.ut === tab); a.onclick = () => viewUsers(m, a.dataset.ut); });
  const ub = $("#ub");
  if (tab === "moi") {
    ub.innerHTML = `<div class="grid g2"><div class="card"><h3>${esc(S.me.full_name || S.me.username)}</h3>
      <p>Identifiant : <b>${esc(S.me.username)}</b><br>Rôle : ${esc(ROLE[S.me.role])}<br>Dernière connexion : ${esc(S.me.last_login || "–")}</p>
      <button class="btn ghost" id="cpw">Changer mon mot de passe</button></div>
      <div class="card"><h3>Jeton API personnel</h3><p class="mono" style="word-break:break-all">${esc(S.me.api_token)}</p>
      <p class="muted" style="font-size:12.5px">Ce jeton donne les mêmes droits que votre compte : ne le partagez pas. Il est révoqué à chaque réinitialisation du mot de passe par l'administrateur.</p>
      <button class="btn ghost small" id="rtok">Régénérer le jeton</button></div></div>`;
    $("#cpw").onclick = () => showPwForm();
    $("#rtok").onclick = async () => { if (!confirm("Régénérer le jeton ? Les scripts utilisant l'ancien jeton cesseront de fonctionner.")) return;
      const r = await api("POST", "/api/me/token"); S.me.api_token = r.api_token; viewUsers(m, "moi"); toast("Nouveau jeton généré"); };
    return;
  }
  if (tab === "journal") {
    const lg = await api("GET", "/api/security/log");
    const lbl = {connexion: "ok", echec: "err", verrouillage: "err", deconnexion: "", mot_de_passe: "info"};
    ub.innerHTML = `<div class="card"><table class="t" style="font-size:12.5px"><tr><th>Date</th><th>Utilisateur</th><th>Événement</th><th>Adresse IP</th><th>Navigateur</th></tr>
      ${lg.map(e => `<tr><td>${esc(e.date)}</td><td>${esc(e.utilisateur)}</td><td><span class="badge ${lbl[e.evenement] ?? "info"}">${esc(e.evenement.replaceAll("_", " "))}</span></td>
      <td class="mono">${esc(e.ip)}</td><td class="muted" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(e.navigateur)}</td></tr>`).join("")}</table></div>`;
    return;
  }
  const us = await api("GET", "/api/users");
  const lic = us.filter(u => u.role !== "fournisseur"), vend = us.filter(u => u.role === "fournisseur");
  const row = (u, i) => `<tr><td>${i}</td><td><b>${esc(u.username)}</b></td><td>${esc(u.full_name)}</td><td>${esc(u.email)}</td>
      <td>${u.role === "administrateur" ? `<span class="badge info">administrateur</span>` : u.role === "fournisseur" ? `<span class="badge">support fournisseur</span>` : "agent"}</td>
      <td>${!u.active ? `<span class="badge">inactif</span>` : u.locked ? `<span class="badge err">verrouillé</span>` : u.must_change_password ? `<span class="badge warn">mdp provisoire</span>` : `<span class="badge ok">actif</span>`}</td>
      <td>${esc(u.last_login ? u.last_login.replace("T", " ") : "jamais")}</td>
      <td style="white-space:nowrap">${isAdmin ? `<button class="btn ghost small" data-u="${u.id}">Réaffecter</button>${u.locked ? ` <button class="btn small" data-unl="${u.id}">Déverrouiller</button>` : ""}` : ""}</td></tr>`;
  ub.innerHTML = `<div class="card"><table class="t"><tr><th>#</th><th>Identifiant</th><th>Nom de l'agent</th><th>Courriel</th><th>Rôle</th><th>État</th><th>Dernière connexion</th><th></th></tr>
    ${lic.map((u, i) => row(u, i + 1)).join("")}</table>
    <p class="muted" style="font-size:12.5px;margin:12px 0 0">Réaffecter un compte : changez le nom et l'identifiant, et attribuez un mot de passe provisoire. L'agent choisira son mot de passe à la première connexion ; ses sessions et son jeton API précédents sont révoqués.
    Après ${5} échecs de connexion, le compte est verrouillé temporairement.</p></div>
    ${vend.length ? `<div class="card" style="margin-top:16px"><h3>Compte du support fournisseur <span class="muted" style="font-weight:400">(hors licence)</span></h3>
      <table class="t">${vend.map(u => row(u, "–")).join("")}</table>
      <p class="muted" style="font-size:12.5px;margin:10px 0 0">Ce compte ne voit que les tickets d'assistance. L'accès aux données n'est possible qu'avec une autorisation temporaire donnée par l'administrateur (page Assistance).</p></div>` : ""}`;
  $$("[data-unl]").forEach(b => b.onclick = async () => { await api("POST", `/api/users/${b.dataset.unl}/unlock`); toast("Compte déverrouillé"); viewUsers(m); });
  $$("[data-u]").forEach(b => b.onclick = () => {
    const u = us.find(x => x.id === +b.dataset.u);
    modal(`Réaffecter le compte ${u.username}`, `<div class="field"><label>Identifiant</label><input id="uu" value="${esc(u.username)}"></div>
      <div class="field"><label>Nom de l'agent</label><input id="un" value="${esc(u.full_name)}"></div>
      <div class="field"><label>Courriel</label><input id="ue" value="${esc(u.email)}"></div>
      <div class="field"><label>Mot de passe provisoire (laisser vide pour conserver)</label><div class="row"><input id="up" type="text" style="flex:1"><button class="btn ghost small" id="gen" type="button">Générer</button></div></div>
      ${u.id !== S.me.id ? `<label class="row"><input type="checkbox" id="ua" ${u.active ? "checked" : ""}> Compte actif</label>` : ""}`,
      async bg => { await api("PUT", `/api/users/${u.id}`, {username: $("#uu", bg).value, full_name: $("#un", bg).value, email: $("#ue", bg).value,
        password: $("#up", bg).value || null, active: $("#ua", bg) ? $("#ua", bg).checked : null}); toast("Compte mis à jour"); viewUsers(m); });
    $("#gen").onclick = () => { const c = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789", r = crypto.getRandomValues(new Uint32Array(12));
      $("#up").value = "P" + [...r].map(x => c[x % c.length]).join("") + "7!"; };
  });
}

/* ---------------------------------------------------------------- SAV */
async function viewSupport(m) {
  const ts = await api("GET", "/api/tickets"), vendor = S.me.role === "fournisseur", isAdmin = S.me.role === "administrateur";
  const acc = S.lic.acces_support_jusqu_au;
  m.innerHTML = `<div class="page-head"><div><h2>${vendor ? "Support — tickets DRANEF" : "Assistance — service après-vente"}</h2><p class="sub">Jours ouvrables, 9 h – 17 h (heure du Maroc), hors jours fériés · inclus sans frais pendant toute la validité de la licence et la période de récupération des données</p></div>
    <div class="actions">${vendor ? "" : `<button class="btn" id="nt">Signaler un incident</button>`}</div></div>
    <div class="grid g4">
      <div class="card"><h3>Contacts dédiés</h3><p style="margin:0">✉ ${esc(S.sys.support_email)}<br>✆ ${esc(S.sys.support_tel)}</p></div>
      <div class="card"><h3>Incident bloquant</h3><p style="margin:0">Prise en charge : <b>≤ 1 j. ouvrable</b><br>Rétablissement / contournement : <b>≤ 2 j.</b></p></div>
      <div class="card"><h3>Incident non bloquant</h3><p style="margin:0">Prise en charge : <b>≤ 2 j. ouvrables</b><br>Correction : <b>≤ 5 j.</b> (sinon calendrier motivé)</p></div>
      <div class="card"><h3>Accès du support aux données</h3><p style="margin:0 0 8px">${acc ? `<span class="badge warn">autorisé jusqu'au ${new Date(acc).toLocaleString("fr-FR")}</span>` : `<span class="badge ok">non autorisé</span>`}</p>
        ${isAdmin ? (acc ? `<button class="btn danger small" id="sacc0">Révoquer</button>` : `<button class="btn ghost small" id="sacc">Autoriser 24 h</button>`) : `<span class="muted" style="font-size:12px">Autorisation par un administrateur DRANEF (Art. 6)</span>`}</div></div>
    <div class="card" style="margin-top:16px"><h3>${vendor ? "Tickets" : "Signalements"}</h3>${ts.length ? `<table class="t"><tr><th>N° de suivi</th><th>Reçu le</th><th>Catégorie</th><th>Nature</th><th>Prise en charge avant</th><th>Résolution avant</th><th>Statut</th></tr>
      ${ts.map(t => `<tr style="cursor:pointer" data-t="${t.id}"><td class="mono"><b>${esc(t.numero)}</b></td><td>${esc(t.recu_le)}</td><td>${esc(t.categorie)}</td>
      <td>${t.bloquant ? `<span class="badge err">bloquant</span>` : `<span class="badge">non bloquant</span>`}<div class="muted" style="font-size:12px;max-width:300px">${esc(t.description.slice(0, 90))}</div></td>
      <td>${esc(t.prise_en_charge_avant)} ${t.retard_prise_en_charge && !t.pris_en_charge_le ? `<span class="badge err">dépassé</span>` : ""}</td>
      <td>${esc(t.resolution_avant)} ${t.retard_resolution ? `<span class="badge err">dépassé</span>` : ""}</td>
      <td><span class="badge ${t.statut === "clos" ? "" : t.statut === "resolu" || t.statut === "contournement" ? "ok" : "info"}">${esc(t.statut_libelle)}</span></td></tr>`).join("")}</table>` : `<div class="empty">Aucun incident signalé.</div>`}</div>`;
  if ($("#sacc")) $("#sacc").onclick = async () => { if (!confirm("Autoriser le support du fournisseur à consulter les données pendant 24 h ?")) return; await api("POST", "/api/license/support-access?hours=24"); await refreshLicense(); viewSupport(m); };
  if ($("#sacc0")) $("#sacc0").onclick = async () => { await api("POST", "/api/license/support-access?hours=0"); await refreshLicense(); viewSupport(m); };
  $$("[data-t]").forEach(r => r.onclick = () => ticketModal(+r.dataset.t, () => viewSupport(m)));
  if ($("#nt")) $("#nt").onclick = () => modal("Signaler un incident", `<div class="field"><label>Catégorie</label><select id="tc">
      <option>Activation / accès</option><option>Dysfonctionnement de la plateforme</option><option>Échec de traitement</option><option>Erreur d'export</option><option>Anomalie de décompte du crédit</option><option>Autre</option></select></div>
    <label class="row" style="margin-bottom:10px"><input type="checkbox" id="tb"> Incident bloquant (accès impossible ou traitements impossibles)</label>
    <div class="field"><label>Description (projet, image, n° de traitement, message d'erreur…)</label><textarea id="td" rows="5"></textarea></div>`,
    async bg => { const t = await api("POST", "/api/tickets", {category: $("#tc", bg).value, blocking: $("#tb", bg).checked, description: $("#td", bg).value});
      toast(`Signalement enregistré : ${t.numero}`); viewSupport(m); }, "Envoyer");
}
async function ticketModal(id, after) {
  const t = await api("GET", `/api/tickets/${id}`), vendor = S.me.role === "fournisseur";
  const st = vendor ? [["pris_en_charge", "Prendre en charge"], ["contournement", "Contournement en place"], ["resolu", "Marquer résolu"]]
    : (t.statut === "resolu" || t.statut === "contournement") ? [["clos", "Clore (résolution confirmée)"], ["pris_en_charge", "Rouvrir"]] : [];
  const bg = modal(`${t.numero} — ${t.categorie}`, `<div class="row" style="gap:6px;flex-wrap:wrap">${t.bloquant ? `<span class="badge err">bloquant</span>` : `<span class="badge">non bloquant</span>`}
      <span class="badge info">${esc(t.statut_libelle)}</span><span class="muted" style="font-size:12.5px">reçu le ${esc(t.recu_le)} par ${esc(t.auteur)} · prise en charge avant ${esc(t.prise_en_charge_avant)} · résolution avant ${esc(t.resolution_avant)}</span></div>
    <p style="white-space:pre-wrap">${esc(t.description)}</p>${t.calendrier ? `<div class="notice warn"><b>Calendrier motivé :</b> ${esc(t.calendrier)}</div>` : ""}
    <div class="thread">${t.messages.map(x => `<div class="m"><small>${esc(x.date)} · ${esc(x.auteur)}${x.kind !== "message" ? " · " + esc(x.kind) : ""}</small><br>${esc(x.body)}</div>`).join("")}</div>
    <div class="field"><label>Message / mesures prises</label><textarea id="tm" rows="3"></textarea></div>
    ${vendor ? `<div class="field"><label>Calendrier motivé (si correction définitive > délai)</label><input id="tsn" placeholder="ex. correctif livré le …, contournement : …"></div>` : ""}
    <div class="row" style="flex-wrap:wrap;gap:6px">${st.map(([k, l]) => `<button class="btn ghost small" data-st="${k}">${l}</button>`).join("")}</div>`,
    async b => { await api("PUT", `/api/tickets/${id}`, {message: $("#tm", b).value, schedule_note: $("#tsn", b)?.value || null}); toast("Ticket mis à jour"); after(); }, "Envoyer le message", true);
  $$("[data-st]", bg).forEach(b => b.onclick = async () => {
    try { await api("PUT", `/api/tickets/${id}`, {status: b.dataset.st, message: $("#tm", bg).value || null}); bg.remove(); toast("Statut mis à jour"); after(); } catch (e) { fail(e); } });
}

/* ---------------------------------------------------------------- données & confidentialité */
async function viewData(m) {
  const s = S.sys, L = S.lic, isAdmin = S.me.role === "administrateur";
  m.innerHTML = `<div class="page-head"><div><h2>Données & confidentialité</h2><p class="sub">Maîtrise des données de l'ANEF — CPT Article 3</p></div>
    <div class="actions">${isAdmin ? `<a class="btn" href="/api/data/export-all">Télécharger l'archive complète</a>` : ""}</div></div>
    <div class="grid g2"><div class="card doc"><h3 style="margin-top:0">Hébergement et localisation</h3><table>
      <tr><th>Hébergeur</th><td>${esc(s.hebergeur)}</td></tr><tr><th>Pays de stockage</th><td>${esc(s.pays_stockage)}</td></tr>
      <tr><th>Pays de traitement</th><td>${esc(s.pays_traitement)}</td></tr><tr><th>Validation ANEF</th><td>Hébergeur et pays soumis à la validation de l'ANEF avant tout transfert de données.</td></tr></table>
      <h3>Sécurité</h3><ul><li>Comptes nominatifs, rôles (administrateur, agent), journal des connexions et des modifications.</li>
      <li>Mots de passe stockés sous forme d'empreinte PBKDF2-SHA256 (310 000 itérations) ; verrouillage après échecs répétés ; changement imposé à la première connexion.</li>
      <li>Échanges chiffrés (HTTPS/TLS) ; données stockées sur volume chiffré (AES-256) ; sauvegardes chiffrées.</li>
      <li>Protection contre les attaques web courantes (CSRF, clickjacking, en-têtes de sécurité, cookies HttpOnly/SameSite).</li>
      <li>Toute intervention du support nécessitant l'accès aux données requiert une autorisation temporaire d'un administrateur DRANEF.</li></ul></div>
    <div class="card doc"><h3 style="margin-top:0">Utilisation des données</h3><ul>
      <li>Les orthophotographies, parcelles, annotations et résultats restent la propriété exclusive de l'ANEF.</li>
      <li><b>Aucune réutilisation ou diffusion</b> des données de l'ANEF et <b>aucun entraînement pour des tiers</b> sans accord écrit préalable.</li>
      <li>Export des données et résultats à tout moment pendant la consommation du crédit, puis pendant au moins <b>${s.retention_jours} jours</b> après la disponibilité des derniers résultats (ou après l'échéance si plus tardive) : actuellement jusqu'au <b>${new Date(L.fin_consultation).toLocaleDateString("fr-FR")}</b>.</li></ul>
      <h3>Conditions de suppression</h3><ul>
      <li>Pendant la licence : suppression d'un projet (administrateur), d'une image ou d'une zone (auteur ou administrateur) — effacement immédiat des fichiers et résultats associés.</li>
      <li>À la fin de la période de consultation : suppression définitive de l'ensemble des données (images, résultats, journaux) dans un délai de 30 jours, sauvegardes comprises, avec <b>procès-verbal de suppression</b> remis à la DRANEF.</li>
      <li>Sur demande écrite de la DRANEF : suppression anticipée après remise de l'archive complète.</li></ul>
      ${isAdmin ? `<p class="muted" style="font-size:12.5px">L'archive complète contient, par projet : résultats (GeoJSON), parcelles, historique des modifications, liste des images ; et l'historique de consommation du crédit.</p>` : ""}</div></div>`;
}

/* ---------------------------------------------------------------- aide & documentation */
function viewHelp(m, tab = "guide") {
  const s = S.sys;
  const T = {
    guide: `<h3>1. Démarrer</h3><p>Créez un <b>projet</b> par chantier (Projets → Nouveau projet). Un projet regroupe les orthophotographies, les parcelles et les résultats.</p>
      <h3>2. Importer les données</h3><p>Onglet <b>Données</b> : importez une orthophotographie géoréférencée (GeoTIFF recommandé, GSD ≤ 2 cm/pixel). La date d'acquisition est lue dans le fichier ou saisie. Définissez ensuite les <b>zones d'intérêt</b> : dessin sur la carte (✎ Zone, double-clic pour terminer) ou import des limites de parcelles (GeoJSON, KML, Shapefile zippé).</p>
      <h3>3. Lancer la détection</h3><p>Onglet <b>Traitement</b> : choisissez l'image et les zones. L'estimation indique la surface analysée, la surface <b>décomptée</b> du crédit et le solde après traitement. Les relances sur les mêmes emprises sont gratuites.</p>
      <h3>4. Contrôler et corriger</h3><table><tr><th>Action</th><th>Comment</th></tr>
      <tr><td>Valider / rejeter un potet</td><td>Cliquer le potet puis <kbd>V</kbd> / <kbd>R</kbd></td></tr><tr><td>Supprimer une fausse détection</td><td>Cliquer puis <kbd>Suppr</kbd></td></tr>
      <tr><td>Ajouter un potet omis</td><td>＋ Potet puis clic au centre ; ⬠ Contour pour dessiner son contour</td></tr><tr><td>Corriger un contour</td><td>Cliquer puis « Corriger le contour » ; « Contour initial » restaure le résultat du modèle</td></tr>
      <tr><td>Filtrer</td><td>Curseur « Confiance ≥ » et couleur par statut ou par confiance</td></tr><tr><td>Annuler un mode</td><td><kbd>Échap</kbd></td></tr></table>
      <p>Onglet <b>Résultats</b> : totaux et densités par parcelle ; « Valider » une parcelle valide toutes ses détections non traitées.</p>
      <h3>5. Exporter</h3><p>Onglet <b>Exports</b> : Shapefile, GeoJSON, KML ou CSV, par image et par parcelle. Chaque archive contient le système de coordonnées, le dictionnaire des champs et les totaux par parcelle.</p>
      <h3>6. Mesurer les performances</h3><p>Onglet <b>Essais</b> : chargez des annotations de référence d'une parcelle de test. La plateforme calcule précision, rappel, erreur de comptage et IoU sur les résultats automatiques <b>avant correction</b>, et produit un rapport imprimable.</p>
      <h3>7. Assistance</h3><p>Page <b>Assistance</b> : chaque signalement reçoit un numéro de suivi, avec les échéances de prise en charge et de résolution.</p>`,
    tech: `<table><tr><th>Caractéristique</th><th>Valeur</th></tr>
      <tr><td>Solution</td><td>${esc(s.app)} ${esc(s.version)} — application web (navigateur récent, aucun logiciel à installer)</td></tr>
      <tr><td>Données d'entrée</td><td>${s.formats.join(", ")} ; RGB ou RGBA, 8 ou 16 bits ; tout système de coordonnées projeté ou géographique</td></tr>
      <tr><td>Taille maximale</td><td>${s.taille_max_go} Go par fichier ; fractionnement possible d'un même lot sans modifier son échéance</td></tr>
      <tr><td>Résolution</td><td>GSD ≤ 2 cm/pixel (contrôlé à l'import)</td></tr>
      <tr><td>Traitement</td><td>Tuilé (2 048 px) avec recouvrement et dédoublonnage aux bordures ; plusieurs traitements simultanés (file de tâches) ; reprise automatique après redémarrage</td></tr>
      <tr><td>Rapidité</td><td>≈ 4 s/ha sur un processeur standard ; engagement : 1 000 ha traités en ≤ 10 jours ouvrables</td></tr>
      <tr><td>Résultats</td><td>Polygone (contour) par potet, identifiant unique, coordonnées, score de confiance, parcelle, date d'acquisition, version du modèle, statut de validation ; totaux par parcelle</td></tr>
      <tr><td>Formats de sortie</td><td>Shapefile (.shp/.shx/.dbf/.prj/.cpg), GeoJSON, KML, CSV — WGS 84 (EPSG:4326) — lisibles dans QGIS et ArcGIS</td></tr>
      <tr><td>Indicateurs</td><td>Précision, rappel (appariement un-à-un, IoU ≥ 0,50), erreur relative de comptage, IoU des contours, fausses détections sur parcelles sans potets</td></tr>
      <tr><td>API</td><td>REST/JSON documentée (OpenAPI) ; jeton personnel ; aucun quota d'appels</td></tr>
      <tr><td>Comptes</td><td>${S.lic.comptes_max} comptes nominatifs simultanés (1 administrateur + ${S.lic.comptes_max - 1} utilisateurs), réaffectables</td></tr>
      <tr><td>Licence</td><td>${fmt0(S.lic.credit_initial_ha)} ha cumulés, 24 mois, sans renouvellement automatique</td></tr></table>`,
    cgu: `<h3>1. Objet</h3><p>Les présentes conditions régissent l'utilisation de ${esc(s.app)} par les agents de la ${esc(s.titulaire)} dans le cadre de la commande ${esc(s.reference)}.</p>
      <h3>2. Licence</h3><p>Droit d'utilisation non exclusif, associé à un crédit de ${fmt0(S.lic.credit_initial_ha)} hectares cumulés, valable jusqu'à épuisement de ce crédit dans la limite de 24 mois à compter de l'activation. La première échéance atteinte met fin au lancement de nouveaux traitements ; les traitements engagés sont achevés sans frais. Aucun renouvellement ni facturation automatique.</p>
      <h3>3. Comptes</h3><p>Les comptes sont nominatifs et personnels. Chaque agent est responsable de la confidentialité de son mot de passe et de son jeton API. L'administrateur DRANEF peut réaffecter les comptes sans frais.</p>
      <h3>4. Données</h3><p>Les données importées et les résultats restent la propriété de l'ANEF. Le fournisseur s'interdit toute réutilisation, diffusion ou utilisation pour l'entraînement de modèles destinés à des tiers sans accord écrit préalable. Voir « Données & confidentialité ».</p>
      <h3>5. Résultats</h3><p>Les résultats automatiques sont fournis avec un score de confiance et doivent faire l'objet d'un contrôle par les agents. La résolution du pixel ne constitue pas une garantie de précision de positionnement.</p>
      <h3>6. Assistance</h3><p>Service après-vente inclus pendant toute la validité de la licence et la période de récupération des données : ${esc(s.support_email)} · ${esc(s.support_tel)}, jours ouvrables 9 h – 17 h.</p>`,
  };
  m.innerHTML = `<div class="page-head"><div><h2>Aide & documentation</h2><p class="sub">Documentation utilisateur, fiche technique et conditions d'utilisation</p></div>
    <div class="actions"><button class="btn ghost" onclick="print()">Imprimer</button></div></div>
    <div class="tabs-inline"><a data-h="guide">Guide utilisateur</a><a data-h="tech">Fiche technique</a><a data-h="cgu">Conditions d'utilisation</a></div>
    <div class="card doc">${T[tab]}</div>`;
  $$("[data-h]").forEach(a => { a.classList.toggle("active", a.dataset.h === tab); a.onclick = () => viewHelp(m, a.dataset.h); });
}

/* ---------------------------------------------------------------- API */
function viewApi(m) {
  const t = S.me.api_token, o = location.origin;
  m.innerHTML = `<div class="page-head"><div><h2>API</h2><p class="sub">API REST documentée : projets, statut des traitements et résultats. Aucun quota d'appels ; seuls les traitements consomment le crédit surfacique.</p></div>
    <div class="actions"><a class="btn" href="/docs" target="_blank">Documentation interactive (OpenAPI)</a><a class="btn ghost" href="/redoc" target="_blank">ReDoc</a></div></div>
    <div class="card"><h3>Authentification</h3><p>En-tête <span class="mono">Authorization: Bearer &lt;jeton&gt;</span>. Votre jeton personnel est dans « Comptes & sécurité → Mon compte ».</p>
    <pre class="code"># Lister les projets
curl -H "Authorization: Bearer $JETON" ${o}/api/projects

# Statut d'un traitement
curl -H "Authorization: Bearer $JETON" ${o}/api/jobs/1

# Lancer une détection
curl -X POST -H "Authorization: Bearer $JETON" -H "Content-Type: application/json" \\
     -d '{"image_id":1,"zone_ids":[1,2]}' ${o}/api/jobs

# Résultats dans une emprise (GeoJSON)
curl -H "Authorization: Bearer $JETON" "${o}/api/projects/1/detections?image_id=1&bbox=-2.072,34.551,-2.069,34.554"

# Télécharger les résultats (geojson | kml | shp | csv)
curl -H "Authorization: Bearer $JETON" -o potets.zip "${o}/api/projects/1/export?format=shp"

# Solde du crédit et historique de consommation
curl -H "Authorization: Bearer $JETON" ${o}/api/license
curl -H "Authorization: Bearer $JETON" "${o}/api/license/consumption?format=csv"</pre>
    <p class="muted" style="font-size:12.5px">Limites : 50 000 détections par requête de lecture (utilisez <span class="mono">bbox</span> ou <span class="mono">zone_id</span>) ; ${esc(String(S.sys.taille_max_go))} Go par image importée.</p></div>`;
}

boot();
