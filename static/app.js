"use strict";
/* Photo Evidence Builder - front end (no build step, no dependencies). */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const EXT_OK = /\.(jpe?g|png|heic|heif|tiff?|webp|bmp)$/i;

const S = { settings: {}, photos: [] };
const cards = new Map(); // photo id -> card element

// ------------------------------------------------------------------ helpers
async function api(method, path, body, isForm = false) {
  const opts = { method, headers: { "X-PEB": "1" } };
  if (body !== undefined) {
    if (isForm) opts.body = body;
    else { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* non-JSON */ }
  if (!res.ok) throw new Error((data && data.error) || `${res.status} ${res.statusText}`);
  return data;
}

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined) e.append(c);
  return e;
}

function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

function toast(msg, isErr = false, ms = 4500) {
  const t = el("div", { class: "toast" + (isErr ? " err" : ""), text: msg });
  $("#toasts").append(t);
  setTimeout(() => t.remove(), ms);
  return t;
}

let pendingSaves = 0;
function setSaving(delta, err) {
  pendingSaves = Math.max(0, pendingSaves + delta);
  const s = $("#saveState");
  if (err) { s.textContent = "Not saved: " + err; s.classList.add("err"); return; }
  s.classList.remove("err");
  s.textContent = pendingSaves ? "Saving…" : "All changes saved";
}

const fmtMB = (b) => (b / 1e6).toFixed(b < 1e6 ? 2 : 1) + " MB";
const fmtCoords = (p) => (p.lat === null || p.lat === undefined) ? "" : `${p.lat.toFixed(6)}, ${p.lon.toFixed(6)}`;
const mapsOn = () => S.settings.map_provider !== "none" &&
  !(S.settings.map_provider === "google" && !S.settings.google_api_key);

// ----------------------------------------------------------------- settings
function fillSettings() {
  for (const input of $$("[data-key]")) {
    const v = S.settings[input.dataset.key];
    if (input.type === "radio") input.checked = String(v) === input.value;
    else if (input.type === "checkbox") input.checked = !!v;
    else if (document.activeElement !== input) input.value = v ?? "";
  }
  $("#keyRow").hidden = S.settings.map_provider !== "google";
  checkANumber();
}

function checkANumber() {
  const v = (S.settings.a_number || "").trim();
  const hint = $("#anumHint");
  const ok = !v || /^A?[-\s]?\d{3}[-\s]?\d{3}[-\s]?\d{3}$/i.test(v) || /^A?\d{7,9}$/i.test(v);
  hint.textContent = ok ? "" : "An A-Number is usually \"A\" followed by 8 or 9 digits.";
  hint.className = "field-hint" + (ok ? "" : " warn");
}

let settingsBuffer = {};
const pushSettings = debounce(async () => {
  const changes = settingsBuffer;
  settingsBuffer = {};
  setSaving(+1);
  try {
    const before = { ...S.settings };
    S.settings = await api("PUT", "/api/settings", changes);
    setSaving(-1);
    fillSettings();
    const mapChanged = ["map_provider", "google_api_key", "map_zoom"].some((k) => before[k] !== S.settings[k]);
    if (mapChanged) { for (const p of S.photos) updateMap(p); queueGeocodeAll(); }
    updateSummary();
    scheduleFit();
  } catch (e) { setSaving(-1, e.message); }
}, 450);

function onSettingInput(e) {
  const input = e.target;
  const key = input.dataset.key;
  if (!key) return;
  let v = input.value;
  if (input.type === "checkbox") v = input.checked;
  if (key === "per_page" || key === "map_zoom") v = parseInt(v, 10);
  S.settings[key] = v;
  settingsBuffer[key] = v;
  if (key === "map_provider") $("#keyRow").hidden = v !== "google";
  if (key === "a_number") checkANumber();
  pushSettings();
  if (key !== "google_api_key") updateSummary();
}

// -------------------------------------------------------------- photo cards
function badge(text, kind) { return el("span", { class: "badge " + (kind || ""), text }); }

function createCard(p) {
  const r = {}; // element refs
  r.num = el("div", { class: "num" });
  r.up = el("button", { class: "icon-btn", title: "Move up", "aria-label": "Move up", text: "↑", onclick: () => move(p.id, -1) });
  r.down = el("button", { class: "icon-btn", title: "Move down", "aria-label": "Move down", text: "↓", onclick: () => move(p.id, +1) });
  const del = el("button", { class: "icon-btn danger", title: "Remove photo", "aria-label": "Remove photo", text: "✕", onclick: () => removePhoto(p.id) });

  const img = el("img", { class: "thumb", alt: p.filename, loading: "lazy", src: `/api/thumb/${p.id}` });

  r.fileLine = el("div", { class: "file-line" });

  // date
  r.dateBadge = el("span");
  r.date = el("input", { type: "date", "aria-label": "Date taken" });
  r.time = el("input", { type: "time", "aria-label": "Time taken" });
  r.resetDate = el("button", { class: "link", text: "Use the photo's own date", onclick: () => patchNow(p.id, { reset: "date" }) });
  const onDate = () => patchNow(p.id, { date: r.date.value, time: r.time.value });
  r.date.addEventListener("change", onDate);
  r.time.addEventListener("change", onDate);

  // location
  r.locBadge = el("span");
  r.place = el("input", { type: "text", placeholder: "Place name or address, e.g. Seattle City Hall, Seattle, WA", "aria-label": "Place" });
  r.coords = el("input", { type: "text", class: "coords", placeholder: "Latitude, longitude (optional)", "aria-label": "Coordinates" });
  r.lookup = el("button", { class: "btn small", text: "Find on map", title: "Look up the place name to get coordinates and a map" });
  r.resetLoc = el("button", { class: "link", text: "Use the photo's GPS", onclick: () => patchNow(p.id, { reset: "coords" }).then(() => queueGeocode(p.id)) });
  r.results = el("div", { class: "results", hidden: true });
  r.map = el("div", { class: "map-box" });
  r.place.addEventListener("input", () => queuePatch(p.id, { place: r.place.value }));
  r.place.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); lookup(p.id); } });
  r.coords.addEventListener("change", () => {
    patchNow(p.id, { coords: r.coords.value }).then(() => queueGeocode(p.id)).catch(() => {});
  });
  r.lookup.addEventListener("click", () => lookup(p.id));

  // people + description
  r.people = el("input", { type: "text", placeholder: "Who is in the photo? e.g. Jane Doe (applicant), John Doe (spouse), his parents", "aria-label": "People pictured" });
  r.desc = el("textarea", { rows: 3, placeholder: "Describe the occasion: what was happening, where, and how it relates to your relationship. Write in English.", "aria-label": "Description" });
  r.fit = el("div", { class: "fit" });
  r.people.addEventListener("input", () => queuePatch(p.id, { people: r.people.value }));
  r.desc.addEventListener("input", () => { queuePatch(p.id, { description: r.desc.value }); autoGrow(r.desc); });

  const card = el("article", { class: "card", "data-id": p.id },
    el("div", { class: "card-ctl" }, r.num, r.up, r.down, del),
    el("div", { class: "thumb-wrap" }, img),
    el("div", { class: "fields" },
      r.fileLine,
      el("div", {},
        el("div", { class: "row-label" }, "Date taken", r.dateBadge),
        el("div", { class: "inline" }, r.date, r.time, r.resetDate)),
      el("div", { class: "loc-grid" },
        el("div", { class: "loc-fields" },
          el("div", { class: "row-label" }, "Location", r.locBadge),
          r.place,
          el("div", { class: "inline" }, el("div", { style: "flex:1;min-width:180px" }, r.coords), r.lookup, r.resetLoc),
          r.results),
        r.map),
      el("div", {},
        el("div", { class: "row-label" }, "People pictured"),
        r.people),
      el("div", {},
        el("div", { class: "row-label" }, "Description"),
        r.desc, r.fit)));
  card._r = card._refs = r;
  card._mapKey = null;
  cards.set(p.id, card);
  updateCard(p, true);
  return card;
}

function autoGrow(t) {
  t.style.height = "auto";
  t.style.height = Math.min(320, Math.max(64, t.scrollHeight + 2)) + "px";
}

function setVal(input, v, force) {
  if (force || document.activeElement !== input) input.value = v ?? "";
}

function updateCard(p, force = false) {
  const card = cards.get(p.id);
  if (!card) return;
  const r = card._r;
  const dims = p.width && p.height ? `${p.width}×${p.height}` : "";
  r.fileLine.textContent = [p.filename, p.camera, dims].filter(Boolean).join("  ·  ");

  setVal(r.date, p.date, force);
  setVal(r.time, p.time, force);
  const hasExifDate = !!(p.exif && p.exif.datetime);
  r.dateBadge.replaceChildren(
    p.date_source === "exif" ? badge("From photo", "ok")
      : p.date_source === "stated" ? badge("Entered by you", "warn")
        : badge(hasExifDate ? "Missing" : "Not in file: please enter", "bad"));
  r.resetDate.hidden = !(hasExifDate && p.date_source !== "exif");

  setVal(r.place, p.place, force);
  setVal(r.coords, fmtCoords(p), force);
  const hasExifGps = !!(p.exif && p.exif.lat !== null && p.exif.lat !== undefined);
  r.locBadge.replaceChildren(
    p.coord_source === "exif" ? badge("GPS from photo", "ok")
      : p.coord_source === "stated" || p.place ? badge("Entered by you", "warn")
        : badge("No GPS in file (optional)", ""));
  r.resetLoc.hidden = !(hasExifGps && p.coord_source !== "exif");
  if (p.lat !== null && p.lat !== undefined && !p.place && mapsOn()) {
    r.place.placeholder = "Looking up place name…";
  } else {
    r.place.placeholder = "Place name or address, e.g. Seattle City Hall, Seattle, WA";
  }
  r.lookup.disabled = !mapsOn();

  setVal(r.people, p.people, force);
  if (force || document.activeElement !== r.desc) { r.desc.value = p.description || ""; requestAnimationFrame(() => autoGrow(r.desc)); }
  updateMap(p);
}

function updateMap(p) {
  const card = cards.get(p.id);
  if (!card) return;
  const box = card._r.map;
  const has = p.lat !== null && p.lat !== undefined;
  const key = has && mapsOn() ? `${p.lat},${p.lon},${S.settings.map_provider},${S.settings.map_zoom},${(S.settings.google_api_key || "").length}` : "";
  if (card._mapKey === key && box.childNodes.length) return;
  card._mapKey = key;
  if (!has) { box.textContent = "No location"; return; }
  if (!mapsOn()) {
    box.textContent = S.settings.map_provider === "google" ? "Add a Google API key in Settings" : "Maps are off";
    return;
  }
  const img = el("img", { alt: "Map preview", src: `/api/map?lat=${p.lat}&lon=${p.lon}&v=${encodeURIComponent(key)}` });
  img.addEventListener("error", () => { box.textContent = "Map unavailable (offline or provider error)"; });
  box.replaceChildren(img);
}

function renderList() {
  const list = $("#list");
  const ids = new Set(S.photos.map((p) => p.id));
  for (const [id, card] of cards) if (!ids.has(id)) { card.remove(); cards.delete(id); }
  S.photos.forEach((p, i) => {
    const card = cards.get(p.id) || createCard(p);
    if (list.children[i] !== card) list.insertBefore(card, list.children[i] || null);
    card._r.num.textContent = i + 1;
    card._r.up.disabled = i === 0;
    card._r.down.disabled = i === S.photos.length - 1;
  });
  $("#empty").hidden = S.photos.length > 0;
  updateSummary();
}

function updateSummary() {
  const n = S.photos.length;
  if (!n) { $("#summary").textContent = ""; return; }
  const per = S.settings.per_page || 2;
  const pages = Math.ceil(n / per) + (S.settings.index_page ? Math.max(1, Math.ceil((n - 30) / 46) + 1) : 0);
  const missing = S.photos.filter((p) => !p.date).length;
  $("#summary").textContent = `${n} photo${n === 1 ? "" : "s"} · about ${pages} page${pages === 1 ? "" : "s"}` +
    (missing ? ` · ${missing} without a date` : "");
}

// -------------------------------------------------------------------- saving
const patchBuffers = new Map();
const patchTimers = new Map();

function queuePatch(id, fields) {
  patchBuffers.set(id, { ...(patchBuffers.get(id) || {}), ...fields });
  clearTimeout(patchTimers.get(id));
  setSaving(0);
  $("#saveState").textContent = "Saving…";
  patchTimers.set(id, setTimeout(() => flushPatch(id), 500));
}

async function flushPatch(id) {
  const fields = patchBuffers.get(id);
  patchBuffers.delete(id);
  if (!fields) return;
  return patchNow(id, fields);
}

async function patchNow(id, fields) {
  setSaving(+1);
  try {
    const p = await api("PATCH", `/api/photos/${id}`, fields);
    const i = S.photos.findIndex((x) => x.id === id);
    if (i >= 0) S.photos[i] = p;
    updateCard(p);
    updateSummary();
    setSaving(-1);
    if ("description" in fields || "people" in fields || "place" in fields || "coords" in fields ||
        "date" in fields || "reset" in fields) scheduleFit();
    return p;
  } catch (e) {
    setSaving(-1, e.message);
    toast(e.message, true);
    const p = S.photos.find((x) => x.id === id);
    if (p) updateCard(p, true);
    throw e;
  }
}

async function flushAll() {
  for (const [id, t] of patchTimers) { clearTimeout(t); await flushPatch(id); }
  patchTimers.clear();
}

// Closing the tab: send any unsaved edits with keepalive so they are not lost.
window.addEventListener("pagehide", () => {
  for (const [id, fields] of patchBuffers) {
    fetch(`/api/photos/${id}`, { method: "PATCH", keepalive: true, body: JSON.stringify(fields),
      headers: { "X-PEB": "1", "Content-Type": "application/json" } });
  }
  patchBuffers.clear();
  if (Object.keys(settingsBuffer).length) {
    fetch("/api/settings", { method: "PUT", keepalive: true, body: JSON.stringify(settingsBuffer),
      headers: { "X-PEB": "1", "Content-Type": "application/json" } });
  }
});

// ------------------------------------------------------------------- fitting
const scheduleFit = debounce(async () => {
  if (!S.photos.length) return;
  try {
    const fits = await api("GET", "/api/fit");
    for (const p of S.photos) {
      const card = cards.get(p.id); const f = fits[p.id];
      if (!card || !f) continue;
      const box = card._r.fit;
      if (!(p.description || "").trim()) { box.className = "fit warn"; box.textContent = "Add a short description of this photo."; }
      else if (!f.fits) { box.className = "fit bad"; box.textContent = `Too long for the layout: about ${f.overflow_chars} characters will be cut off. Shorten it${S.settings.per_page === 3 ? " or switch to 2 per page" : ""}.`; }
      else if (f.font_size < (S.settings.per_page === 3 ? 8.5 : 9)) { box.className = "fit warn"; box.textContent = `Fits, printed slightly smaller (${f.font_size} pt).`; }
      else { box.className = "fit ok"; box.textContent = "✓ Fits the page"; }
    }
  } catch (_) { /* non-critical */ }
}, 700);

// ----------------------------------------------------------------- geocoding
const geoQueue = [];
let geoBusy = false;
function queueGeocode(id) {
  if (!geoQueue.includes(id)) geoQueue.push(id);
  runGeoQueue();
}
function queueGeocodeAll() {
  for (const p of S.photos) if (p.lat !== null && p.lat !== undefined && !p.place) queueGeocode(p.id);
}
async function runGeoQueue() {
  if (geoBusy || !mapsOn()) return;
  geoBusy = true;
  let errShown = false;
  while (geoQueue.length) {
    const id = geoQueue.shift();
    const cur = S.photos.find((x) => x.id === id);
    if (!cur || cur.lat === null || cur.lat === undefined || cur.place) continue;
    try {
      const p = await api("POST", `/api/photos/${id}/geocode`);
      const i = S.photos.findIndex((x) => x.id === id);
      if (i >= 0) { S.photos[i] = p; updateCard(p); }
    } catch (e) {
      if (!errShown) { toast("Place lookup failed: " + e.message, true, 7000); errShown = true; }
    }
  }
  geoBusy = false;
  scheduleFit();
}

async function lookup(id) {
  const card = cards.get(id);
  const r = card._r;
  const q = r.place.value.trim();
  if (!q) { toast("Type a place name or address first."); r.place.focus(); return; }
  if (!mapsOn()) { toast("Choose a map provider in Settings to look up places, or type coordinates.", true); return; }
  r.lookup.disabled = true;
  try {
    const results = await api("GET", "/api/geocode/search?q=" + encodeURIComponent(q));
    if (!results.length) { toast("No match found. Try adding the city or country."); return; }
    r.results.replaceChildren(...results.map((res) =>
      el("button", { type: "button", text: res.label, onclick: async () => {
        r.results.hidden = true;
        await flushPatch(id);
        await patchNow(id, { coords: `${res.lat}, ${res.lon}` });
      } })));
    r.results.hidden = false;
    const close = (e) => { if (!r.results.contains(e.target)) { r.results.hidden = true; document.removeEventListener("mousedown", close); } };
    document.addEventListener("mousedown", close);
  } catch (e) { toast(e.message, true); }
  finally { r.lookup.disabled = !mapsOn(); }
}

// ----------------------------------------------------------- list actions
async function move(id, dir) {
  const i = S.photos.findIndex((p) => p.id === id);
  const j = i + dir;
  if (i < 0 || j < 0 || j >= S.photos.length) return;
  [S.photos[i], S.photos[j]] = [S.photos[j], S.photos[i]];
  renderList();
  try { await api("POST", "/api/order", { order: S.photos.map((p) => p.id) }); }
  catch (e) { toast(e.message, true); }
}

async function removePhoto(id) {
  const p = S.photos.find((x) => x.id === id);
  if (!p || !confirm(`Remove ${p.filename} from the list?\n\n(Your original file elsewhere on your computer is not affected.)`)) return;
  try {
    await api("DELETE", `/api/photos/${id}`);
    S.photos = S.photos.filter((x) => x.id !== id);
    renderList();
  } catch (e) { toast(e.message, true); }
}

async function sortByDate() {
  await flushAll();
  try {
    const { order } = await api("POST", "/api/sort");
    const byId = new Map(S.photos.map((p) => [p.id, p]));
    S.photos = order.map((id) => byId.get(id)).filter(Boolean);
    renderList();
    toast("Sorted from oldest to newest. Photos without a date are at the end.");
  } catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------------ uploads
async function addFiles(fileList) {
  const files = Array.from(fileList || []);
  const ok = files.filter((f) => EXT_OK.test(f.name));
  const skipped = files.length - ok.length;
  if (!ok.length) { if (skipped) toast("Those files are not supported images.", true); return; }
  const progress = toast(`Adding photos… 0 of ${ok.length}`, false, 600000);
  const errors = [];
  for (let i = 0; i < ok.length; i++) {
    progress.textContent = `Adding photos… ${i + 1} of ${ok.length}`;
    const fd = new FormData();
    fd.append("file", ok[i], ok[i].name);
    try {
      const p = await api("POST", "/api/photos", fd, true);
      S.photos.push(p);
      renderList();
      queueGeocode(p.id);
    } catch (e) { errors.push(e.message); }
  }
  progress.remove();
  const added = ok.length - errors.length;
  if (added) toast(`Added ${added} photo${added === 1 ? "" : "s"}.` + (skipped ? ` Skipped ${skipped} unsupported file(s).` : ""));
  for (const m of errors.slice(0, 5)) toast(m, true, 8000);
  if (errors.length > 5) toast(`…and ${errors.length - 5} more errors.`, true, 8000);
  scheduleFit();
}

// ----------------------------------------------------------------- generate
async function generate() {
  if (!S.photos.length) { toast("Add some photos first."); return; }
  await flushAll();
  const btn = $("#btnGenerate");
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>Building PDF…';
  try {
    const res = await api("POST", "/api/generate");
    // generation may have looked up missing place names: show them in the cards
    const fresh = await api("GET", "/api/project");
    for (const p of fresh.photos) {
      const i = S.photos.findIndex((x) => x.id === p.id);
      if (i >= 0 && S.photos[i].place !== p.place) { S.photos[i] = p; updateCard(p); }
    }
    showResult(res);
  } catch (e) {
    toast(e.message, true, 9000);
  } finally {
    btn.disabled = false;
    btn.textContent = "Generate PDF";
  }
}

function showResult(res) {
  $("#modalTitle").textContent = res.files.length > 1 ? `Your PDF is ready (${res.files.length} files)` : "Your PDF is ready";
  const body = $("#modalBody");
  body.replaceChildren();
  for (const f of res.files) {
    const href = f.url + "?t=" + Date.now();
    body.append(el("div", { class: "file-row" },
      el("div", {},
        el("div", { class: "name", text: f.name }),
        el("div", { class: "meta", text: `${f.pages} page${f.pages === 1 ? "" : "s"} · ${fmtMB(f.bytes)} · photos ${f.photos}` })),
      el("div", { class: "inline" },
        el("a", { class: "btn", href, target: "_blank", rel: "noopener", text: "Open" }),
        el("a", { class: "btn", href, download: f.name, text: "Download" }))));
  }
  const notes = [];
  notes.push(`Photos are embedded at ${res.dpi} dpi (JPEG quality ${res.jpeg_quality}).`);
  if (res.reduced) notes.push("Quality was lowered automatically to keep the file under USCIS's 12 MB online-filing limit.");
  if (res.split) notes.push("Even at the smallest setting the photos exceed 12 MB, so they were split into several files. Upload each file.");
  if (S.settings.target === "paper") notes.push("To print: use \"Actual size\" (100%), single-sided, on plain white US Letter paper. Do not staple or bind.");
  else notes.push("Upload this PDF as evidence in your USCIS online account. It is a standard, unencrypted PDF.");
  body.append(el("p", { class: "note", text: notes.join(" ") }));
  if (res.warnings && res.warnings.length) {
    body.append(el("ul", { class: "warn-list" }, res.warnings.map((w) => el("li", { text: w }))));
  }
  $("#modal").hidden = false;
  $("#btnCloseModal").focus();
}

// ---------------------------------------------------------------------- init
function wire() {
  $("#btnAdd").addEventListener("click", () => $("#fileInput").click());
  $("#btnAddEmpty").addEventListener("click", () => $("#fileInput").click());
  $("#fileInput").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  $("#btnSort").addEventListener("click", sortByDate);
  $("#btnGenerate").addEventListener("click", generate);
  $("#btnCloseModal").addEventListener("click", () => { $("#modal").hidden = true; });
  $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("#modal").hidden = true; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#modal").hidden = true; });
  $("#btnReveal").addEventListener("click", () => api("POST", "/api/reveal").catch((e) => toast(e.message, true)));

  for (const input of $$("[data-key]")) {
    input.addEventListener(input.matches("input[type=text], input:not([type]), input[type=password]") ? "input" : "change", onSettingInput);
  }

  // drag & drop anywhere
  let depth = 0;
  const overlay = $("#dropOverlay");
  const hasFiles = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
  window.addEventListener("dragenter", (e) => { if (!hasFiles(e)) return; e.preventDefault(); depth++; overlay.hidden = false; });
  window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener("dragleave", (e) => { if (!hasFiles(e)) return; depth = Math.max(0, depth - 1); if (!depth) overlay.hidden = true; });
  window.addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault(); depth = 0; overlay.hidden = true;
    addFiles(e.dataTransfer.files);
  });
}

async function init() {
  wire();
  try {
    const data = await api("GET", "/api/project");
    S.settings = data.settings;
    S.photos = data.photos;
    if (!data.heif_supported) toast("HEIC (iPhone) photos are not supported on this computer until pillow-heif is installed.", true, 10000);
    fillSettings();
    renderList();
    setSaving(0);
    queueGeocodeAll();
    scheduleFit();
  } catch (e) {
    toast("Could not load the project: " + e.message, true, 15000);
  }
}

init();
