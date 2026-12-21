/* ios-perf UI. Plain JavaScript, no build step and no network access beyond this local server. */
"use strict";

// ---------------------------------------------------------------- helpers

const SVG_NS = "http://www.w3.org/2000/svg";
const ICONS = {
  refresh: "M4 4v5h5M20 20v-5h-5M5.6 15a7 7 0 0 0 12.3 1.9M18.4 9A7 7 0 0 0 6.1 7.1",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4.2-4.2",
  phone: "M8 2h8a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zM11 18h2",
  flag: "M5 21V4M5 4h11l-2 4 2 4H5",
  rocket: "M5 15c-1.5 1.5-2 5-2 5s3.5-.5 5-2M9 15l-3-3c1-3 4-8 12-9-1 8-6 11-9 12zM14.5 9.5h.01",
  wifi: "M2 8.5a15 15 0 0 1 20 0M5 12a10 10 0 0 1 14 0M8.5 15.5a5 5 0 0 1 7 0M12 19h.01",
  terminal: "M4 5h16v14H4zM8 10l2 2-2 2M12 14h4",
  info: "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 16v-4M12 8h.01",
  stop: "M7 7h10v10H7z",
  check: "M5 12.5l4.5 4.5L19 7.5",
  alert: "M12 3l10 18H2zM12 10v4M12 17.5h.01",
  x: "M6 6l12 12M18 6L6 18",
  hand: "M8 13V5.5a1.5 1.5 0 0 1 3 0V12M11 11V4.5a1.5 1.5 0 0 1 3 0V12M14 11.5v-5a1.5 1.5 0 0 1 3 0V15a6 6 0 0 1-6 6h-1a6 6 0 0 1-4.8-2.4L3 15.5a1.5 1.5 0 0 1 2.3-1.9L8 16",
  rec: "M12 18a6 6 0 1 0 0-12 6 6 0 0 0 0 12z",
  clock: "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 7v5l3 2",
  report: "M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6",
  compare: "M8 3v18M16 3v18M4 7h4M16 17h4M4 12h4M16 12h4",
  plus: "M12 5v14M5 12h14",
  usb: "M12 2v14M9 5l3-3 3 3M8 10v3l4 3 4-3v-2M7 9h2v2H7zM15 8h2v3h-2zM10 19a2 2 0 1 0 4 0 2 2 0 0 0-4 0",
  bolt: "M13 2L4 14h7l-1 8 9-12h-7z",
  folder: "M3 6h6l2 2h10v11H3z",
  external: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6",
};

function icon(name, cls = "icon") {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", cls);
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.9");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(SVG_NS, "path");
  path.setAttribute("d", ICONS[name] || "");
  svg.appendChild(path);
  return svg;
}

/** Build an element. Strings become text nodes, so device data never turns into HTML. */
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "value") el.value = v;
    else if (k === "checked") el.checked = !!v;
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  append(el, kids);
  return el;
}

function append(el, kids) {
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.appendChild(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

function replace(el, ...kids) {
  if (!el) return;
  el.replaceChildren();
  append(el, kids);
}

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {}, credentials: "same-origin" };
  if (opts.body !== undefined) {
    init.method = opts.method || "POST";
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, init);
  if (resp.status === 401) {
    location.reload();
    throw new Error("session expired");
  }
  const text = await resp.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { error: text }; }
  if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
  return data;
}

let toastTimer = null;
function toast(message, bad = false) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.className = "toast show" + (bad ? " bad" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = "toast"; }, bad ? 6000 : 3200);
}

const fmt = {
  num(v, digits = 1, unit = "") {
    if (v === null || v === undefined || Number.isNaN(v)) return "Not measured";
    const n = Number(v).toLocaleString(undefined, { maximumFractionDigits: digits });
    return unit ? `${n} ${unit}` : n;
  },
  short(v, digits = 1, unit = "") {
    return v === null || v === undefined ? "—" : fmt.num(v, digits, unit);
  },
  clock(s) {
    s = Math.max(0, Math.floor(s || 0));
    const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
    const two = (x) => String(x).padStart(2, "0");
    return hh ? `${hh}:${two(mm)}:${two(ss)}` : `${two(mm)}:${two(ss)}`;
  },
  duration(s) {
    if (s === null || s === undefined) return "—";
    s = Math.round(s);
    if (s < 60) return `${s} s`;
    const m = Math.floor(s / 60);
    return m < 60 ? `${m} min ${s % 60} s` : `${Math.floor(m / 60)} h ${m % 60} min`;
  },
  date(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    // The year only when it is not this year: "16 Dec, 12:32".
    const opts = { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };
    if (d.getFullYear() !== new Date().getFullYear()) opts.year = "numeric";
    return d.toLocaleString(undefined, opts);
  },
};

function hue(text) {
  let x = 0;
  for (const c of text || "") x = (x * 31 + c.charCodeAt(0)) >>> 0;
  return x % 360;
}

/** The app's real icon (read from the iPhone, cached on disk); its letter shows until it loads. */
function appIcon(app, cls = "app-icon", udid = null) {
  const label = (app && (app.name || app.bundleId)) || "?";
  const letter = label.replace(/[^\p{L}\p{N}]/gu, "").charAt(0).toUpperCase() || "?";
  const hh = hue((app && app.bundleId) || label);
  const tile = h("div", {
    class: cls,
    style: `background: linear-gradient(135deg, hsl(${hh} 55% 50%), hsl(${(hh + 30) % 360} 55% 40%))`,
    "aria-hidden": "true",
  }, letter);
  if (app && app.bundleId) {
    const q = new URLSearchParams({ bundle: app.bundleId });
    if (udid) q.set("udid", udid);
    const img = h("img", { alt: "", loading: "lazy", decoding: "async", src: `/api/icon?${q}` });
    img.addEventListener("load", () => tile.classList.add("has-img"));
    img.addEventListener("error", () => img.remove());
    tile.appendChild(img);
  }
  return tile;
}

function appVersion(app) {
  if (!app) return "";
  if (app.version && app.build && app.build !== app.version) return `${app.version} (${app.build})`;
  return app.version || app.build || "";
}

function median(values) {
  const v = values.filter((x) => typeof x === "number").sort((a, b) => a - b);
  if (!v.length) return null;
  const mid = Math.floor(v.length / 2);
  return v.length % 2 ? v[mid] : (v[mid - 1] + v[mid]) / 2;
}

// ---------------------------------------------------------------- state

const S = {
  version: "",
  devices: [],
  devicesError: null,
  devicesLoaded: false,
  udid: localStorage.getItem("ios-perf.udid") || null,
  apps: {},
  appsError: {},
  appsLoading: {},
  appQuery: "",
  journeys: [],
  runs: null,
  doctor: {},
  session: null,
  logSeq: 0,
  log: [],
  tab: "steps",
  overlayClosed: false,
  frameUrl: null,
  frameBusy: false,
  compare: { result: null, busy: false },
  runsFilter: { app: "", query: "" },
  runsSelected: [],
  phoneSize: localStorage.getItem("ios-perf.phoneSize") || "small",
  booted: false,
};

/** Phone frame sizes (height in px): small by default so the panel and warnings stay in view. */
const PHONE_SIZES = [["small", "S", "Small", 440], ["medium", "M", "Medium", 580], ["large", "L", "Large", 760]];

const route = () => (location.hash.replace(/^#\/?/, "").split("?")[0] || "live");
const routeQuery = () => new URLSearchParams(location.hash.split("?")[1] || "");

// ---------------------------------------------------------------- polling

async function pollState() {
  try {
    const data = await api(`/api/state?logAfter=${S.logSeq}`);
    S.version = data.version;
    S.proxyHint = data.proxyHint || null;
    document.getElementById("version").textContent = `v${data.version}`;
    const prev = S.session;
    const s = data.session;
    if (s) {
      if (!prev || prev.startedAt !== s.startedAt) { S.log = []; S.overlayClosed = false; }
      S.log.push(...(s.log || []));
      if (S.log.length > 600) S.log.splice(0, S.log.length - 600);
      S.logSeq = s.logSeq;
    }
    S.session = s;
    updatePill();
    if (route() === "session") updateSession(prev);
    if (prev && prev.active && s && !s.active) S.runs = null; // a new run package exists
  } catch (err) {
    console.warn("state poll failed", err);
  }
}

function updatePill() {
  const s = S.session;
  const pill = document.getElementById("session-pill");
  const show = s && s.active && route() !== "session";
  pill.classList.toggle("hidden", !show);
  if (show) {
    document.getElementById("session-pill-text").textContent =
      s.phase === "recording" ? `Recording ${fmt.clock(s.elapsedS)}` : PHASES[s.phase]?.chip || "Test running";
  }
}

async function loadDevices(force = false) {
  if (S.session && S.session.active && !force) return;
  try {
    const data = await api("/api/devices");
    S.devices = data.devices || [];
    S.devicesError = data.error || null;
  } catch (err) {
    S.devicesError = err.message;
  }
  S.devicesLoaded = true;
  if (!S.devices.find((d) => d.udid === S.udid)) {
    S.udid = S.devices.length ? S.devices[0].udid : null;
  }
  if (route() === "live") {
    renderRail();
    if (S.udid && !S.apps[S.udid] && !S.appsLoading[S.udid]) loadApps(S.udid);
    else renderPicker();
  }
}

async function loadApps(udid, refresh = false) {
  S.appsLoading[udid] = true;
  S.appsError[udid] = null;
  if (route() === "live") renderPicker();
  try {
    const data = await api(`/api/apps?udid=${encodeURIComponent(udid)}${refresh ? "&refresh=1" : ""}`);
    S.apps[udid] = data.apps || [];
  } catch (err) {
    S.appsError[udid] = err.message;
  }
  S.appsLoading[udid] = false;
  if (route() === "live") renderPicker();
}

async function loadRuns(force = false) {
  if (S.runs && !force) return S.runs;
  const data = await api("/api/runs");
  S.runs = data.runs || [];
  return S.runs;
}

async function loadJourneys() {
  try {
    const data = await api("/api/journeys");
    S.journeys = data.journeys || [];
  } catch { S.journeys = []; }
}

// ---------------------------------------------------------------- router

const view = () => document.getElementById("view");

function render() {
  const r = route();
  document.querySelectorAll("[data-nav]").forEach((a) => {
    a.classList.toggle("active", a.dataset.nav === r || (r === "session" && a.dataset.nav === "live"));
  });
  if (r !== "session") stopFrames();
  closeDrawer();
  // A short fade when the screen changes (not on the live refreshes that re-render it).
  const v = view();
  v.classList.remove("enter");
  void v.offsetWidth;
  v.classList.add("enter");
  clearTimeout(render.fade);
  render.fade = setTimeout(() => v.classList.remove("enter"), 260);
  if (r === "session") renderSession();
  else if (r === "runs") renderRuns();
  else if (r === "compare") renderCompare();
  else renderLive();
  updatePill();
  document.title = `ios-perf · ${{ live: "Live test", session: "Session", runs: "Runs", compare: "Compare" }[r] || "Live test"}`;
}

// ---------------------------------------------------------------- live test: devices + apps

function renderLive() {
  replace(view(), h("div", { class: "lab" },
    h("aside", { class: "rail", "aria-label": "Devices" },
      h("div", { class: "rail-head" },
        h("h2", {}, "Devices"),
        h("button", { class: "icon-btn", title: "Refresh devices", "aria-label": "Refresh devices",
          onclick: () => loadDevices(true) }, icon("refresh"))),
      h("div", { class: "rail-tabs", role: "tablist" },
        h("span", { class: "rail-tab active", role: "tab", "aria-selected": "true" }, "iOS · USB")),
      h("div", { class: "rail-body", id: "rail-body" }),
      h("div", { class: "rail-foot" },
        "Real iPhones on this computer's USB. Unlock the phone and keep it on the cable.")),
    h("section", { class: "picker", id: "picker" })));
  renderRail();
  renderPicker();
  if (!S.devicesLoaded) loadDevices();
}

function deviceStatus(d) {
  if (d.error && !d.paired) return { cls: "chip-warn", text: "Not trusted", dot: "dot-warn" };
  if (!d.paired) return { cls: "chip-warn", text: "Tap Trust", dot: "dot-warn" };
  if (d.developerMode === false) return { cls: "chip-bad", text: "Developer Mode off", dot: "dot-bad" };
  return { cls: "chip-ok", text: "Ready", dot: "dot-ok" };
}

function renderRail() {
  const body = document.getElementById("rail-body");
  if (!body) return;
  if (!S.devicesLoaded) {
    replace(body, h("div", { "aria-busy": "true", "aria-label": "Looking for iPhones" },
      [1, 2].map(() => h("div", { class: "device skeleton-row" },
        h("div", { class: "skeleton", style: "width:30px;height:46px;border-radius:8px" }),
        h("div", { class: "grow" }, h("div", { class: "skeleton line", style: "width:70%" }), h("div", { class: "skeleton line", style: "width:45%" }))))));
    return;
  }
  if (!S.devices.length) {
    replace(body, h("div", { class: "empty" },
      icon("usb"),
      h("h2", {}, "No iPhone found"),
      h("p", {}, S.devicesError || "Connect the iPhone with a USB cable and unlock it."),
      h("button", { class: "btn btn-sm", onclick: () => loadDevices(true) }, icon("refresh"), "Look again")));
    return;
  }
  const groups = {};
  for (const d of S.devices) {
    const major = (d.iosVersion || "").split(".")[0];
    const key = major ? `iOS ${major}` : "iOS";
    (groups[key] = groups[key] || []).push(d);
  }
  replace(body, Object.entries(groups).map(([label, list]) => [
    h("div", { class: "group-label" }, label),
    list.map((d) => {
      const st = deviceStatus(d);
      return h("button", {
        class: "device" + (d.udid === S.udid ? " selected" : ""),
        "aria-pressed": d.udid === S.udid ? "true" : "false",
        onclick: () => selectDevice(d.udid),
      },
      h("div", { class: "device-art" }),
      h("div", { class: "device-info" },
        h("div", { class: "device-name" }, d.model || d.productType || "iPhone"),
        h("div", { class: "device-meta" },
          `iOS ${d.iosVersion || "?"}`,
          d.batteryPct !== undefined && d.batteryPct !== null
            ? h("span", { class: "nowrap" }, d.charging ? icon("bolt", "icon") : null, `${d.batteryPct} %`)
            : null),
        h("div", { class: "device-meta", style: "margin-top:4px" },
          h("span", { class: `chip ${st.cls}` }, h("span", { class: `dot ${st.dot}` }), st.text),
          d.name ? h("span", { class: "muted", title: d.udid }, d.name) : null)));
    }),
  ]));
}

function selectDevice(udid) {
  S.udid = udid;
  localStorage.setItem("ios-perf.udid", udid);
  renderRail();
  if (!S.apps[udid]) loadApps(udid);
  else renderPicker();
}

function currentDevice() {
  return S.devices.find((d) => d.udid === S.udid) || null;
}

function renderPicker() {
  const el = document.getElementById("picker");
  if (!el) return;
  const d = currentDevice();
  const inner = h("div", { class: "picker-inner" });
  if (!d) {
    append(inner, [h("div", { class: "card empty", style: "margin-top:40px" },
      icon("phone"),
      h("h2", {}, "Connect an iPhone to start"),
      h("p", {}, "1. Plug the iPhone into this computer with a USB cable and unlock it."),
      h("p", {}, "2. Tap Trust on the iPhone when it asks."),
      h("p", {}, "3. Turn on Developer Mode: Settings › Privacy & Security › Developer Mode."))]);
    replace(el, inner);
    return;
  }
  const st = deviceStatus(d);
  const apps = S.apps[d.udid];
  if (S.session && S.session.active) {
    append(inner, [h("div", { class: "notice notice-info running-note" }, icon("rec"),
      h("div", { class: "grow" }, h("b", {}, `A test of ${S.session.device.app || S.session.bundleId} is running.`),
        " Stop it before you start another one."),
      h("a", { class: "btn btn-sm btn-primary", href: "#/session" }, "Back to the test"))]);
  }
  append(inner, [
    h("div", { class: "picker-head" },
      h("div", {},
        h("h1", {}, "Choose the app to test"),
        h("p", {}, `${d.model || "iPhone"} · iOS ${d.iosVersion || "?"}`,
          apps ? ` · ${apps.length} apps installed` : "")),
      h("span", { class: `chip ${st.cls}` }, h("span", { class: `dot ${st.dot}` }), st.text)),
  ]);
  if (!d.paired) {
    append(inner, [notice("warn", "alert",
      "This computer is not trusted yet. Unlock the iPhone, tap Trust and enter the passcode, then refresh.")]);
  } else if (d.developerMode === false) {
    append(inner, [notice("bad", "alert",
      "Developer Mode is off. On the iPhone: Settings › Privacy & Security › Developer Mode › On, then restart it.")]);
  }
  const search = h("input", {
    class: "input", type: "search", placeholder: "Search apps by name or bundle ID",
    value: S.appQuery, "aria-label": "Search apps",
    oninput: (e) => { S.appQuery = e.target.value; renderAppGrid(); },
  });
  append(inner, [h("div", { class: "picker-tools" },
    h("div", { class: "search" }, icon("search"), search),
    h("button", { class: "btn", onclick: () => loadApps(d.udid, true) }, icon("refresh"), "Refresh apps")),
  h("div", { id: "app-grid" })]);
  replace(el, inner);
  renderAppGrid();
}

function renderAppGrid() {
  const grid = document.getElementById("app-grid");
  if (!grid) return;
  const d = currentDevice();
  if (!d) return;
  if (S.appsLoading[d.udid] && !S.apps[d.udid]) {
    replace(grid, h("div", { class: "apps", "aria-busy": "true", "aria-label": "Reading the apps on the iPhone" },
      Array.from({ length: 12 }, () => h("div", { class: "app-card skeleton-card" },
        h("div", { class: "skeleton", style: "width:48px;height:48px;border-radius:12px" }),
        h("div", { class: "grow" }, h("div", { class: "skeleton line", style: "width:65%" }), h("div", { class: "skeleton line", style: "width:35%" }))))));
    return;
  }
  if (S.appsError[d.udid]) {
    replace(grid, notice("bad", "alert", `Could not list the apps: ${S.appsError[d.udid]}`));
    return;
  }
  const q = S.appQuery.trim().toLowerCase();
  const apps = (S.apps[d.udid] || []).filter((a) =>
    !q || (a.name || "").toLowerCase().includes(q) || a.bundleId.toLowerCase().includes(q));
  if (!apps.length) {
    replace(grid, h("div", { class: "card empty" },
      h("h2", {}, q ? "No app matches" : "No apps installed"),
      h("p", {}, q ? "Try another name or bundle ID." : "Install the build you want to test on the iPhone, then refresh.")));
    return;
  }
  replace(grid, h("div", { class: "apps" }, apps.map((a) =>
    h("button", { class: "app-card", onclick: () => openDrawer(a), title: `${a.name || a.bundleId}\n${a.bundleId}` },
      appIcon(a, "app-icon", d.udid),
      h("div", { class: "app-text" },
        h("div", { class: "app-name" }, a.name || a.bundleId),
        h("div", { class: "app-sub" }, a.version || a.build || "—"))))));
}

function notice(kind, iconName, ...text) {
  return h("div", { class: `notice notice-${kind}`, role: kind === "bad" ? "alert" : null }, icon(iconName), h("div", {}, ...text));
}

// ---------------------------------------------------------------- start drawer

let drawer = null;

function closeDrawer() {
  if (drawer) { drawer.remove(); drawer = null; document.removeEventListener("keydown", drawerKeys); }
}

function drawerKeys(e) { if (e.key === "Escape") closeDrawer(); }

async function openDrawer(app) {
  const d = currentDevice();
  if (!d) return;
  if (S.session && S.session.active) {
    toast("A test is already running: stop it first.", true);
    location.hash = "#/session";
    return;
  }
  await loadJourneys();
  const journeys = S.journeys.filter((j) => !j.app || j.app === app.bundleId);
  const form = {
    name: app.version || app.build || "test",
    stepsMode: journeys.length ? "file" : "free",
    journeyFile: journeys.length ? journeys[0].file : "",
    stepsText: "",
    launches: 5,
    video: true, syslog: true, crashlogs: true, har: false,
    harPort: Number(localStorage.getItem("ios-perf.harPort")) || (S.proxyHint && S.proxyHint.port) || 8080,
    minutes: "",
  };

  const nameInput = h("input", { class: "input", value: form.name, maxlength: "80", required: true,
    oninput: (e) => { form.name = e.target.value; } });
  const stepsBox = h("div");
  const checksBox = h("div");
  const startBtn = h("button", { class: "btn btn-primary btn-lg", onclick: start }, icon("rec"), "Start test");
  const footNote = h("span", { class: "muted", style: "font-size:12px;flex:1" });

  function renderSteps() {
    const seg = h("div", { class: "seg", role: "tablist" },
      [["free", "Mark as I go"], ["file", "Journey file"], ["type", "Type the steps"]].map(([k, label]) =>
        h("button", { class: form.stepsMode === k ? "active" : "", type: "button", role: "tab",
          "aria-selected": form.stepsMode === k ? "true" : "false",
          onclick: () => { form.stepsMode = k; renderSteps(); } }, label)));
    let body;
    if (form.stepsMode === "free") {
      body = h("p", { class: "hint" }, "Type each step's name in the session panel when you begin it. A step lasts until the next one starts.");
    } else if (form.stepsMode === "file") {
      body = journeys.length
        ? [h("select", { class: "select", "aria-label": "Journey file", onchange: (e) => { form.journeyFile = e.target.value; renderSteps(); } },
            journeys.map((j) => h("option", { value: j.file, selected: j.file === form.journeyFile ? "selected" : null }, j.file))),
          h("p", { class: "hint" }, (journeys.find((j) => j.file === form.journeyFile) || journeys[0]).steps.join(" → "))]
        : h("p", { class: "hint" }, `No journey file for this app in the journeys/ folder. Add one (app: ${app.bundleId}) or type the steps.`);
    } else {
      body = [h("textarea", { class: "textarea", placeholder: "login\ndashboard_load\nportfolio_view", "aria-label": "Steps, one per line",
          oninput: (e) => { form.stepsText = e.target.value; } }, form.stepsText),
        h("p", { class: "hint" }, "One step per line, in order. The session panel then offers the next one with a single click.")];
    }
    replace(stepsBox, seg, body);
  }

  function renderChecks() {
    const c = S.doctor[d.udid];
    if (!c || c.running) {
      replace(checksBox, h("div", { class: "notice notice-info" }, h("span", { class: "spinner" }),
        h("div", {}, "Checking the iPhone and this computer… (about 10 seconds)")));
      startBtn.disabled = true;
      footNote.textContent = "";
      return;
    }
    if (c.error) {
      replace(checksBox, notice("bad", "alert", `The checks did not run: ${c.error}`),
        h("button", { class: "btn btn-sm", onclick: runChecks }, icon("refresh"), "Check again"));
      startBtn.disabled = false;
      return;
    }
    const checks = (c.report.checks || []).filter((x) => x.status !== "SKIP");
    const fails = checks.filter((x) => x.status === "FAIL");
    const dot = { PASS: "dot-ok", WARN: "dot-warn", FAIL: "dot-bad" };
    replace(checksBox,
      fails.length
        ? notice("bad", "alert", `${fails.length} check${fails.length > 1 ? "s" : ""} failed. Fix ${fails.length > 1 ? "them" : "it"} and check again.`)
        : notice("ok", "check", "The iPhone is ready."),
      h("div", { class: "checks" }, checks.map((x) =>
        h("div", { class: "check" }, h("span", { class: `dot ${dot[x.status] || "dot-off"}` }),
          h("div", {}, h("b", {}, x.title), h("small", {}, x.detail),
            x.fix && x.status !== "PASS" ? h("small", { class: "fix" }, x.fix) : null)))),
      h("div", { style: "margin-top:8px" },
        h("button", { class: "btn btn-sm btn-ghost", onclick: runChecks }, icon("refresh"), "Check again")));
    startBtn.disabled = fails.length > 0;
    footNote.textContent = fails.length ? "Fix the failed checks first." : "";
  }

  async function runChecks() {
    S.doctor[d.udid] = { running: true };
    renderChecks();
    try {
      const report = await api("/api/doctor", { body: { udid: d.udid } });
      S.doctor[d.udid] = report.checks ? { report, at: Date.now() } : { error: report.error || "no result" };
    } catch (err) {
      S.doctor[d.udid] = { error: err.message };
    }
    if (drawer) renderChecks();
  }

  async function start() {
    if (!form.name.trim()) { nameInput.focus(); toast("Give the test a name, e.g. the build number.", true); return; }
    const body = {
      udid: d.udid, bundleId: app.bundleId, name: form.name.trim(), launches: Number(form.launches),
      video: form.video, syslog: form.syslog, crashlogs: form.crashlogs, har: form.har,
      harPort: form.harPort,
      durationS: form.minutes ? Math.round(Number(form.minutes) * 60) : null,
    };
    if (form.stepsMode === "file" && form.journeyFile) body.journeyFile = form.journeyFile;
    if (form.har && !(form.harPort >= 1024 && form.harPort <= 65535)) {
      toast("The proxy port must be a number from 1024 to 65535.", true); return;
    }
    if (form.har) localStorage.setItem("ios-perf.harPort", String(form.harPort));
    if (form.stepsMode === "type") {
      const steps = form.stepsText.split(/\n|,/).map((s) => s.trim()).filter(Boolean);
      if (steps.length) body.journeySteps = steps;
    }
    startBtn.disabled = true;
    try {
      S.session = await api("/api/session/start", { body });
      S.log = []; S.logSeq = 0; S.tab = "steps"; S.overlayClosed = false;
      closeDrawer();
      location.hash = "#/session";
    } catch (err) {
      toast(err.message, true);
      startBtn.disabled = false;
    }
  }

  const hint = S.proxyHint;
  const harText = h("div");
  const showHarText = () => {
    harText.textContent = hint && hint.address
      ? `Settings › Wi-Fi › ⓘ › Configure Proxy › Manual: server ${proxyServer(hint)}, port ${form.harPort || "?"}. Same Wi-Fi as this computer.`
      : "This computer has no network address: connect it to the same Wi-Fi as the iPhone.";
  };
  showHarText();
  const harHint = h("div", { class: "notice notice-info hidden", style: "margin:4px 0 8px 28px" }, icon("wifi"),
    h("div", { class: "grow" },
      h("b", {}, "Set the iPhone's proxy before you start"),
      harText,
      h("div", { class: "stepper", style: "margin-top:8px" },
        h("input", { class: "input", type: "number", min: "1024", max: "65535", value: String(form.harPort),
          "aria-label": "Proxy port", oninput: (e) => { form.harPort = Number(e.target.value) || 0; showHarText(); } }),
        h("span", {}, "proxy port (change it when another program on this computer uses it)"))));
  const toggle = (key, title, text) => h("label", { class: "toggle" },
    h("input", { type: "checkbox", checked: form[key], onchange: (e) => {
      form[key] = e.target.checked;
      if (key === "har") harHint.classList.toggle("hidden", !form.har);
    } }),
    h("span", {}, h("b", {}, title), h("small", {}, text)));

  closeDrawer();
  drawer = h("div", { class: "scrim", onclick: (e) => { if (e.target === drawer) closeDrawer(); } },
    h("div", { class: "drawer", role: "dialog", "aria-modal": "true", "aria-label": "Start a test" },
      h("div", { class: "drawer-head" },
        appIcon(app, "app-icon lg", d.udid),
        h("div", { class: "grow" },
          h("h2", {}, app.name || app.bundleId),
          h("div", { class: "muted small" }, `${appVersion(app)} · ${app.bundleId}`),
          h("div", { class: "muted small" }, `on ${d.model || "iPhone"} · iOS ${d.iosVersion || "?"}`)),
        h("button", { class: "icon-btn", "aria-label": "Close", onclick: closeDrawer }, icon("x"))),
      h("div", { class: "drawer-body" },
        h("div", { class: "section" },
          h("label", { class: "field" }, h("span", {}, "Test name"), nameInput,
            h("div", { class: "hint" }, "Usually the build. It names the results folder and the report."))),
        h("div", { class: "section" }, h("h3", {}, "Steps"), stepsBox),
        h("div", { class: "section" },
          h("h3", {}, "Launch time"),
          h("div", { class: "stepper" },
            h("input", { class: "input", type: "number", min: "0", max: "10", value: String(form.launches),
              "aria-label": "Launches of each kind", oninput: (e) => { form.launches = Math.max(0, Math.min(10, Number(e.target.value) || 0)); } }),
            h("span", {}, "cold and warm launches before recording")),
          h("div", { class: "hint" }, "The tool closes and opens the app itself. Leave the phone alone until the screen says Recording. 0 skips this.")),
        h("div", { class: "section" },
          h("h3", {}, "Capture"),
          toggle("video", "Screen video", "Also shows the phone's screen here while recording."),
          toggle("syslog", "Device logs", "The app's log lines and errors."),
          toggle("crashlogs", "Crash reports", "Crash reports the app creates during the test."),
          toggle("har", "API calls (HAR)", "Records the app's API calls through a proxy on this computer."),
          harHint),
        h("div", { class: "section" },
          h("h3", {}, "Time limit"),
          h("div", { class: "stepper" },
            h("input", { class: "input", type: "number", min: "1", placeholder: "—", "aria-label": "Time limit in minutes",
              oninput: (e) => { form.minutes = e.target.value; } }),
            h("span", {}, "minutes (empty: until you press Stop)"))),
        h("div", { class: "section" }, h("h3", {}, "iPhone checks"), checksBox)),
      h("div", { class: "drawer-foot" },
        footNote,
        h("button", { class: "btn", onclick: closeDrawer }, "Cancel"),
        startBtn)));
  document.body.appendChild(drawer);
  document.addEventListener("keydown", drawerKeys);
  renderSteps();
  const cached = S.doctor[d.udid];
  if (!cached || cached.error || (cached.at && Date.now() - cached.at > 10 * 60 * 1000)) runChecks();
  else renderChecks();
  nameInput.focus();
  nameInput.select();
}

// ---------------------------------------------------------------- capture warnings

/** "Mac.local (or 10.0.0.5)", the name first because it survives DHCP address changes. */
function proxyServer(p) {
  if (!p) return "this computer";
  return p.name ? `${p.name} (or ${p.address})` : p.address || "this computer";
}

/** Problems a tester can still act on while recording: no video frames, no proxy traffic. */
function captureWarnings(s) {
  const out = [];
  if (s.phase !== "recording") return out;
  const c = s.capture || {};
  const v = c.video;
  if (s.options.video && s.video && v) {
    if (v.frames === 0 && (v.stalled || s.elapsedS >= 15)) {
      out.push({
        key: "video",
        title: "No screen images from the iPhone",
        text: "This test will have no video and no live screen. The iPhone's screen capture is stuck: restart the iPhone after this test (power off and on). The other measurements are not affected.",
      });
    } else if (v.frames > 0 && v.lastFrameAgoS !== null && v.lastFrameAgoS > 15) {
      out.push({
        key: "video",
        title: `The iPhone stopped sending screen images ${Math.round(v.lastFrameAgoS)} s ago`,
        text: "The rest of the video will be a still picture. Restart the iPhone after this test.",
      });
    }
  }
  const pc = c.proxy;
  if (s.options.har && s.proxy && pc && pc.connections === 0 && s.elapsedS >= 20) {
    out.push({
      key: "har",
      title: "No traffic from the iPhone reaches the proxy",
      text: `No API calls are being recorded. On the iPhone: Settings › Wi-Fi › ⓘ › Configure Proxy › Manual, server ${proxyServer(s.proxy)}, port ${s.proxy.port}, on the same Wi-Fi as this computer. Calls made before it is set are not captured.`,
      action: ["How to set it", () => { S.tab = "network"; renderPanel(); markTools(); }],
    });
  }
  return out;
}

// ---------------------------------------------------------------- checks before recording

const CHECK_DOT = { pass: "dot-ok", fail: "dot-bad", note: "dot-warn", pending: "dot-off" };

function checkRows(checks, onlyFailed = false) {
  return h("div", { class: "checks" }, checks.filter((c) => !onlyFailed || c.status === "fail").map((c) =>
    h("div", { class: `check check-${c.status}` },
      c.status === "running" ? h("span", { class: "spinner spinner-sm" }) : h("span", { class: `dot ${CHECK_DOT[c.status] || "dot-off"}` }),
      h("div", {}, h("b", {}, c.label), c.detail ? h("small", {}, c.detail) : null,
        c.fix && c.status !== "pass" ? h("small", { class: "fix" }, c.fix) : null))));
}

/** The checklist under the banner while the run checks the captures (and after a failed check). */
function renderRunChecks(s) {
  const box = document.getElementById("s-checks");
  if (!box) return;
  const show = (s.checks || []).length && (s.phase === "checking" || (s.phase === "failed" && s.checksFailed));
  const sig = show ? JSON.stringify(s.checks) : "";
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  replace(box, show ? checkRows(s.checks) : null);
}

/** Start the same test again (after a failed check). */
async function retryTest() {
  const s = S.session;
  if (!s) return;
  const body = {
    udid: s.udid, bundleId: s.bundleId, name: s.name, launches: s.options.launches,
    video: s.options.video, har: s.options.har, syslog: s.options.syslog, crashlogs: s.options.crashlogs,
    durationS: s.options.durationS,
  };
  if ((s.journey || []).length) body.journeySteps = s.journey;
  try {
    S.session = await api("/api/session/start", { body });
    S.log = []; S.logSeq = 0; S.tab = "steps"; S.overlayClosed = false;
    renderSession();
  } catch (err) {
    toast(err.message, true);
  }
}

function renderWarnings(s) {
  const box = document.getElementById("s-alerts");
  if (!box) return;
  const list = captureWarnings(s);
  const sig = list.map((w) => w.key + w.title).join("|");
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  replace(box, list.map((w) => h("div", { class: "stage-alert", role: "alert" },
    icon("alert"),
    h("div", { class: "grow" }, h("b", {}, w.title), h("div", {}, w.text)),
    w.action ? h("button", { class: "btn btn-sm", onclick: w.action[1] }, w.action[0]) : null)));
}

// ---------------------------------------------------------------- session

const PHASES = {
  starting_process: { chip: "Connecting", cls: "ph-busy", banner: "busy", icon: "usb",
    big: "Connecting to the iPhone…", small: "Opening the developer services. Takes a few seconds." },
  preparing: { chip: "Connecting", cls: "ph-busy", banner: "busy", icon: "usb",
    big: "Connecting to the iPhone…", small: "Opening the developer services. Takes a few seconds." },
  checking: { chip: "Checking", cls: "ph-busy", banner: "busy", icon: "check",
    big: "Checking before recording…", small: "Making sure every capture works. Leave the phone unlocked; this takes up to 30 seconds." },
  launch_timing: { chip: "Timing launches", cls: "ph-wait", banner: "wait", icon: "hand",
    big: "Hands off the phone", small: "The tool is closing and opening the app to time its launches." },
  starting: { chip: "Starting", cls: "ph-busy", banner: "busy", icon: "rec",
    big: "Starting the recording…", small: "Leave the app open. Recording starts in a moment." },
  recording: { chip: "Recording", cls: "ph-rec", banner: "rec", icon: "rec",
    big: "Recording: use the app on the phone now", small: "" },
  stopping: { chip: "Stopping", cls: "ph-busy", banner: "busy", icon: "clock",
    big: "Stopping…", small: "Finishing the video and collecting crash reports." },
  packaging: { chip: "Building report", cls: "ph-busy", banner: "busy", icon: "report",
    big: "Building the report…", small: "Analysing the recording. This takes a few seconds." },
  done: { chip: "Finished", cls: "ph-done", banner: "done", icon: "check",
    big: "The report is ready", small: "" },
  failed: { chip: "Stopped", cls: "ph-bad", banner: "bad", icon: "alert",
    big: "The test did not finish", small: "" },
};

function renderSession() {
  const s = S.session;
  if (!s) {
    replace(view(), h("div", { class: "page" }, h("div", { class: "card empty" },
      icon("phone"), h("h2", {}, "No test is running"),
      h("p", {}, "Pick an iPhone and an app to start one."),
      h("a", { class: "btn btn-primary", href: "#/live" }, "Start a test"))));
    return;
  }
  const app = { name: s.device.app || s.bundleId, bundleId: s.bundleId, version: s.device.version, build: s.device.build };
  const tools = [
    ["steps", "flag", "Steps"], ["launch", "rocket", "Launch"], ["network", "wifi", "Network"],
    ["log", "terminal", "Log"], ["details", "info", "Details"],
  ];
  replace(view(), h("div", { class: "session" },
    h("div", { class: "sbar" },
      h("a", { class: "btn btn-sm btn-bar", href: "#/live", title: "Back to Home (a running test keeps recording)" },
        h("span", { "aria-hidden": "true" }, "←"), "Home"),
      h("span", { class: "sbar-sep" }),
      appIcon(app, "app-icon", s.udid),
      h("div", { class: "sbar-title" },
        h("b", { id: "s-app" }, `${app.name} ${appVersion(app)}`.trim()),
        h("span", { id: "s-device" }, deviceLine(s))),
      h("div", { class: "sbar-mid" }, h("span", { id: "s-phase", class: "phase-chip" })),
      h("div", { class: "timer", id: "s-timer", "aria-label": "Recording time" }),
      h("div", { id: "s-stop" })),
    h("div", { class: "workspace" },
      h("nav", { class: "tools", "aria-label": "Session tools" },
        tools.map(([key, ic, label]) => h("button", {
          class: "tool" + (S.tab === key ? " active" : ""), dataset: { tab: key }, title: label,
          onclick: () => { S.tab = key; renderPanel(); markTools(); },
        }, icon(ic), label)),
        h("div", { class: "spacer" }),
        h("button", { class: "tool stop", id: "tool-stop", onclick: stopTest, title: "Stop and build the report" }, icon("stop"), "Stop")),
      h("div", { class: "stage", id: "stage" },
        h("div", { class: "banner", id: "s-banner" }),
        h("div", { class: "stage-checks", id: "s-checks" }),
        h("div", { class: "stage-alerts", id: "s-alerts" }),
        h("div", { class: "phone", id: "s-phone", style: `--phone-h:${phoneHeight()}px` }, h("div", { class: "island" }),
          h("div", { class: "screen", id: "s-screen" }),
          h("span", { class: "live-tag hidden", id: "s-live" }, "LIVE · ~1 fps")),
        h("div", { class: "size-seg", role: "group", "aria-label": "Phone size" },
          PHONE_SIZES.map(([key, short, label]) => h("button", {
            type: "button", class: S.phoneSize === key ? "active" : "", title: `${label} phone`,
            "aria-pressed": S.phoneSize === key ? "true" : "false", dataset: { size: key },
            onclick: () => setPhoneSize(key),
          }, short)))),
      h("aside", { class: "panel", "aria-label": "Session panel" },
        h("div", { class: "panel-head" }, h("h2", { id: "panel-title" }), h("span", { id: "panel-extra" })),
        h("div", { class: "panel-step", id: "panel-step" }),
        h("div", { class: "panel-body", id: "panel-body" })))));
  updateSession(null, true);
}

function phoneHeight() {
  return (PHONE_SIZES.find((x) => x[0] === S.phoneSize) || PHONE_SIZES[0])[3];
}

function setPhoneSize(key) {
  S.phoneSize = key;
  localStorage.setItem("ios-perf.phoneSize", key);
  const phone = document.getElementById("s-phone");
  if (phone) phone.style.setProperty("--phone-h", `${phoneHeight()}px`);
  document.querySelectorAll(".size-seg button").forEach((b) => {
    b.classList.toggle("active", b.dataset.size === key);
    b.setAttribute("aria-pressed", b.dataset.size === key ? "true" : "false");
  });
}

function deviceLine(s) {
  const dev = s.device || {};
  return [dev.modelName || dev.model || dev.name || "iPhone", dev.iosVersion ? `iOS ${dev.iosVersion}` : null, s.name ? `“${s.name}”` : null]
    .filter(Boolean).join(" · ");
}

function markTools() {
  document.querySelectorAll(".tool[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === S.tab));
}

function updateSession(prev, full = false) {
  const s = S.session;
  if (!s || !document.getElementById("s-phase")) { if (route() === "session") renderSession(); return; }
  const ph = PHASES[s.phase] || PHASES.preparing;
  const chip = document.getElementById("s-phase");
  chip.className = `phase-chip ${ph.cls}`;
  replace(chip, s.phase === "recording" ? h("span", { class: "rec-dot" }) : null, ph.chip);
  replace(document.getElementById("s-device"), deviceLine(s));
  const appName = s.device.app || s.bundleId;
  replace(document.getElementById("s-app"), `${appName} ${appVersion({ version: s.device.version, build: s.device.build })}`.trim());

  const timer = document.getElementById("s-timer");
  const recording = s.phase === "recording";
  replace(timer, h("span", { class: "rec-dot" + (recording ? "" : " off") }), fmt.clock(s.elapsedS),
    s.options.durationS ? h("span", { class: "muted", style: "font-size:12px" }, `/ ${fmt.clock(s.options.durationS)}`) : null);

  const stopBox = document.getElementById("s-stop");
  const toolStop = document.getElementById("tool-stop");
  if (s.active) {
    const before = !["recording"].includes(s.phase);
    const busy = ["stopping", "packaging"].includes(s.phase);
    replace(stopBox, h("button", { class: "btn btn-danger", disabled: busy ? true : null, onclick: stopTest },
      busy ? h("span", { class: "spinner" }) : icon("stop"), busy ? "Stopping…" : before ? "Cancel test" : "Stop & build report"));
    toolStop.disabled = busy;
  } else {
    replace(stopBox, h("a", { class: "btn btn-primary", href: "#/live" }, icon("plus"), "New test"));
    toolStop.disabled = true;
  }

  // banner
  const banner = document.getElementById("s-banner");
  banner.className = `banner ${ph.banner}`;
  let small = ph.small;
  let extra = null;
  let big = ph.big;
  let bannerIcon = ph.icon;
  if (s.phase === "launch_timing") {
    const n = s.launchCount || s.options.launches || 0;
    const cold = s.launches.filter((l) => l.kind === "cold").length;
    const warm = s.launches.filter((l) => l.kind === "warm").length;
    small = `Launch ${Math.min(cold + warm + 1, 2 * n)} of ${2 * n}: cold ${cold}/${n} · warm ${warm}/${n}. Recording starts after the last one.`;
    extra = h("div", { class: "progress" }, h("i", { style: `width:${n ? ((cold + warm) / (2 * n)) * 100 : 0}%` }));
  } else if (s.phase === "recording") {
    small = s.nextStep ? `Next step: “${s.nextStep}”. Press Start step in the panel when you begin it.`
      : s.journey.length ? "All journey steps are marked. Press Stop when you finish." : "Mark each step in the panel as you begin it. Press Stop when you finish.";
  } else if (s.phase === "failed" && s.checksFailed && !s.cancelled) {
    big = "Not ready to record";
    small = "A check failed, so nothing was recorded. Fix it below and press Try again.";
  } else if (s.phase === "failed") {
    small = s.error || "See the log for details.";
    if (s.cancelled) {
      banner.className = "banner busy";
      big = "Test cancelled";
      bannerIcon = "x";
    }
  } else if (s.phase === "done") {
    small = s.resultsFolder ? `Saved in ${s.resultsFolder}` : "";
  }
  replace(banner, icon(bannerIcon), h("div", {}, h("div", { class: "big" }, big), small ? h("div", { class: "small" }, small) : null, extra));

  // screen
  const screen = document.getElementById("s-screen");
  const live = ["recording", "stopping"].includes(s.phase) && s.video;
  document.getElementById("s-live").classList.toggle("hidden", !(live && S.frameUrl));
  if (live) {
    startFrames();
    const v = (s.capture || {}).video;
    const stuck = v && v.frames === 0 && (v.stalled || s.elapsedS >= 15);
    if (!S.frameUrl && stuck && !screen.querySelector(".screen-empty.stuck")) {
      replace(screen, h("div", { class: "screen-empty stuck" }, icon("alert"), h("p", {}, "The iPhone is not sending screen images.")));
    } else if (!S.frameUrl && !stuck && !screen.querySelector(".screen-empty.waiting")) {
      replace(screen, h("div", { class: "screen-empty waiting" }, h("span", { class: "spinner" }), h("p", {}, "Waiting for the first screen image…")));
    }
  } else {
    stopFrames();
    const msg = s.phase === "recording" && !s.video ? "Screen video is off for this test."
      : ["done", "failed", "packaging"].includes(s.phase) ? "The recording has ended."
        : "The phone's screen shows here once recording starts.";
    replace(screen, h("div", { class: "screen-empty" }, icon("phone"), h("p", {}, msg)));
  }

  renderRunChecks(s);
  renderWarnings(s);
  renderStepBar();
  if (full || !prev || prev.phase !== s.phase || prev.steps.length !== s.steps.length
      || prev.launches.length !== s.launches.length || S.tab === "log" || S.tab === "details"
      || (S.tab === "network" && JSON.stringify(prev.capture) !== JSON.stringify(s.capture))) {
    renderPanel(prev && prev.phase !== s.phase);
  }
  renderOverlay();
}

let framesTimer = null;
function startFrames() {
  if (framesTimer) return;
  framesTimer = setInterval(fetchFrame, 900);
  fetchFrame();
}
function stopFrames() {
  if (framesTimer) { clearInterval(framesTimer); framesTimer = null; }
  if (S.frameUrl) { URL.revokeObjectURL(S.frameUrl); S.frameUrl = null; }
}
async function fetchFrame() {
  if (S.frameBusy) return;
  S.frameBusy = true;
  try {
    const resp = await fetch("/api/session/frame", { credentials: "same-origin" });
    if (resp.status === 200) {
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const screen = document.getElementById("s-screen");
      if (screen) {
        let img = screen.querySelector("img");
        if (!img) { img = h("img", { alt: "Live screen of the iPhone" }); replace(screen, img); }
        img.src = url;
        document.getElementById("s-live").classList.remove("hidden");
      }
      if (S.frameUrl) URL.revokeObjectURL(S.frameUrl);
      S.frameUrl = url;
    }
  } catch { /* next tick */ }
  S.frameBusy = false;
}

function askConfirm({ title, text, ok, danger = false }) {
  return new Promise((resolve) => {
    const done = (answer) => { scrim.remove(); document.removeEventListener("keydown", keys); resolve(answer); };
    const keys = (e) => { if (e.key === "Escape") done(false); };
    const okBtn = h("button", { class: danger ? "btn btn-danger" : "btn btn-primary", onclick: () => done(true) }, ok);
    const scrim = h("div", { class: "scrim center", onclick: (e) => { if (e.target === scrim) done(false); } },
      h("div", { class: "result-card dialog", role: "alertdialog", "aria-modal": "true", "aria-label": title },
        h("h2", {}, title), h("p", { class: "muted" }, text),
        h("div", { class: "actions", style: "justify-content:flex-end" },
          h("button", { class: "btn", onclick: () => done(false) }, "Keep going"), okBtn)));
    document.body.appendChild(scrim);
    document.addEventListener("keydown", keys);
    okBtn.focus();
  });
}

async function stopTest() {
  const s = S.session;
  if (!s || !s.active) return;
  const before = s.phase !== "recording";
  const sure = await askConfirm(before
    ? { title: "Cancel this test?", text: "Nothing has been recorded yet, so no report will be built.", ok: "Cancel test", danger: true }
    : { title: "Stop recording?", text: `The report is built from the ${fmt.clock(s.elapsedS)} recorded so far, with ${s.steps.length} step${s.steps.length === 1 ? "" : "s"}.`, ok: "Stop & build report", danger: true });
  if (!sure) return;
  try {
    S.session = await api("/api/session/stop", { body: {} });
    updateSession(null, true);
  } catch (err) {
    toast(err.message, true);
  }
}

async function markStep(name) {
  name = (name || "").trim();
  if (!name) { toast("Type a step name first.", true); return false; }
  try {
    const r = await api("/api/session/step", { body: { name } });
    toast(`Step “${r.step}” started at ${r.clock}`);
    await pollState();
    return true;
  } catch (err) {
    toast(err.message, true);
    return false;
  }
}

/**
 * While a test runs, the step box stays at the top of the panel on every tab (Network, Log, …),
 * so marking a step never depends on which tab is open. On the Steps tab the tab has its own.
 * Redrawn only when what it shows changes, so a half-typed name is kept.
 */
function renderStepBar() {
  const s = S.session;
  const bar = document.getElementById("panel-step");
  if (!bar) return;
  const show = s && s.active && S.tab !== "steps";
  const recording = show && s.phase === "recording";
  const sig = show ? [S.tab, recording, s.nextStep || ""].join("|") : "";
  if (bar.dataset.sig === sig) return;
  bar.dataset.sig = sig;
  if (!show) { replace(bar); return; }
  const input = h("input", { class: "input", placeholder: "Step name, e.g. login", "aria-label": "Step name",
    disabled: recording ? null : true, maxlength: "64",
    onkeydown: async (e) => { if (e.key === "Enter" && await markStep(input.value)) input.value = ""; } });
  replace(bar,
    h("div", { class: "step-row" }, input,
      h("button", { class: "btn btn-primary", disabled: recording ? null : true,
        onclick: async () => { if (await markStep(input.value)) input.value = ""; } }, "Start step")),
    recording && s.nextStep
      ? h("button", { class: "btn btn-sm btn-block", style: "margin-top:8px",
          onclick: (e) => { e.target.disabled = true; markStep(s.nextStep); } }, icon("flag"), `Start “${s.nextStep}”`)
      : null,
    recording ? null : h("div", { class: "hint" }, "Steps can be marked once recording starts."));
}

function renderPanel() {
  renderStepBar();
  const s = S.session;
  const body = document.getElementById("panel-body");
  if (!s || !body) return;
  const title = document.getElementById("panel-title");
  const extra = document.getElementById("panel-extra");
  replace(extra);
  const recording = s.phase === "recording";
  if (S.tab === "steps") {
    title.textContent = "Steps";
    const marked = s.steps;
    const kids = [];
    if (s.nextStep && s.active) {
      kids.push(h("div", { class: "next-step" },
        h("small", {}, "Next step"),
        h("b", {}, s.nextStep),
        h("button", { class: "btn btn-primary btn-block", disabled: recording ? null : true,
          onclick: (e) => { e.target.disabled = true; markStep(s.nextStep); } }, icon("flag"), "Start step"),
        recording ? null : h("div", { class: "hint" }, "Available once recording starts.")));
    }
    const input = h("input", { class: "input", placeholder: s.journey.length ? "Other step name" : "Step name, e.g. login",
      "aria-label": "Step name", disabled: recording ? null : true, maxlength: "64",
      onkeydown: async (e) => { if (e.key === "Enter" && await markStep(input.value)) input.value = ""; } });
    if (s.active) {
      kids.push(h("div", { class: "step-row" }, input,
        h("button", { class: s.journey.length ? "btn" : "btn btn-primary", disabled: recording ? null : true,
          onclick: async () => { if (await markStep(input.value)) input.value = ""; } }, "Start step")));
      if (!s.journey.length && !marked.length) {
        kids.push(h("p", { class: "hint" }, "A step lasts until the next one starts. The report then shows CPU, memory, frames and network for each step."));
      }
    }
    if (s.journey.length) {
      const done = new Set(marked.map((m) => m.name));
      const current = marked.length ? marked[marked.length - 1].name : null;
      kids.push(h("h3", { style: "margin:8px 0 4px" }, "Journey"));
      kids.push(h("ol", { class: "steplist" }, s.journey.map((name, i) => {
        const m = marked.filter((x) => x.name === name).pop();
        return h("li", { class: name === current ? "current" : done.has(name) ? "done" : "" },
          h("span", { class: "num" }, done.has(name) && name !== current ? icon("check", "icon") : String(i + 1)),
          name, m ? h("span", { class: "t" }, fmt.clock(m.t)) : null);
      })));
    }
    const extraMarks = marked.filter((m) => !s.journey.includes(m.name));
    if (extraMarks.length || (!s.journey.length && marked.length)) {
      kids.push(h("h3", { style: "margin:16px 0 4px" }, s.journey.length ? "Other steps" : "Marked steps"));
      kids.push(h("ol", { class: "steplist" }, (s.journey.length ? extraMarks : marked).map((m, i, arr) =>
        h("li", { class: i === arr.length - 1 && s.active ? "current" : "done" },
          h("span", { class: "num" }, String(i + 1)), m.name, h("span", { class: "t" }, fmt.clock(m.t))))));
    }
    replace(body, kids);
    if (recording && !s.nextStep) setTimeout(() => input.focus(), 0);
  } else if (S.tab === "launch") {
    title.textContent = "Launch time";
    const n = s.launchCount || s.options.launches || 0;
    if (!n) { replace(body, h("p", { class: "muted" }, "Launch timing is off for this test.")); return; }
    const cold = s.launches.filter((l) => l.kind === "cold");
    const warm = s.launches.filter((l) => l.kind === "warm");
    const p50 = (list) => median(list.map((l) => l.ms));
    replace(body,
      h("div", { class: "tiles", style: "grid-template-columns:1fr 1fr" },
        h("div", { class: "tile" }, h("small", {}, `Cold p50 (${cold.length}/${n})`), h("b", {}, fmt.short(p50(cold), 0, "ms"))),
        h("div", { class: "tile" }, h("small", {}, `Warm p50 (${warm.length}/${n})`), h("b", {}, fmt.short(p50(warm), 0, "ms")))),
      s.launches.length
        ? h("table", { class: "launch-table" },
            h("thead", {}, h("tr", {}, h("th", {}, "Launch"), h("th", {}, "Time"), h("th", {}, "Note"))),
            h("tbody", {}, s.launches.map((l) => h("tr", {},
              h("td", {}, `${l.kind} ${l.index}/${l.count}`),
              h("td", { class: "mono" }, l.ms === null ? "—" : `${Math.round(l.ms)} ms`),
              h("td", { class: "muted" }, l.error || "")))))
        : h("p", { class: "muted" }, s.phase === "launch_timing" ? "The first launch is being timed…" : "No launch timed yet."),
      h("p", { class: "hint" }, "Cold: the app was closed. Warm: the app was in the background. Times come from iOS's own launch measurement."));
  } else if (S.tab === "network") {
    title.textContent = "Network";
    if (!s.options.har) {
      replace(body, h("p", { class: "muted" }, "API call capture (HAR) is off for this test. Per-app network traffic is still measured."));
      return;
    }
    if (!s.proxy) {
      replace(body, h("p", { class: "muted" }, "The proxy starts with the recording…"));
      return;
    }
    const pc = (s.capture || {}).proxy;
    let status;
    if (!pc) {
      status = notice("info", "wifi", "Checking for traffic from the iPhone…");
    } else if (pc.connections === 0) {
      status = notice("warn", "alert", h("b", {}, "No traffic from the iPhone yet."), " Set the proxy as below; it is picked up at once, no restart needed.");
    } else {
      const calls = pc.requests ?? null;
      status = notice("ok", "check", h("b", {}, `${pc.connections} connection${pc.connections === 1 ? "" : "s"} from the iPhone`),
        pc.clients && pc.clients.length ? ` (${pc.clients.join(", ")})` : "",
        calls === null ? ". API calls are being recorded." : `. ${calls} API call${calls === 1 ? "" : "s"} recorded so far (the whole phone's traffic).`);
    }
    replace(body,
      status,
      pc && pc.untrustedHosts && pc.untrustedHosts.length
        ? notice("warn", "alert", `The iPhone refused the proxy's certificate for ${pc.untrustedHosts.join(", ")}. If that is the app's own server, install and trust the certificate (step 4), or the app pins its certificates.`)
        : null,
      h("dl", { class: "kv", style: "margin:12px 0" },
        h("dt", {}, "Server"), h("dd", { class: "mono" }, s.proxy.name || s.proxy.address),
        s.proxy.name ? [h("dt", {}, "or"), h("dd", { class: "mono" }, s.proxy.address)] : null,
        h("dt", {}, "Port"), h("dd", { class: "mono" }, String(s.proxy.port))),
      h("ol", { style: "padding-left:18px;margin:0;line-height:1.7" },
        h("li", {}, "Connect the iPhone to the same Wi-Fi as this computer."),
        h("li", {}, "Settings › Wi-Fi › ⓘ › Configure Proxy › Manual."),
        h("li", {}, `Server ${proxyServer(s.proxy)}, port ${s.proxy.port}.`),
        h("li", {}, "First time only: open http://mitm.it in Safari, install the profile, then trust it in Settings › General › About › Certificate Trust Settings."),
        h("li", {}, "Turn the proxy off after the test.")),
      h("p", { class: "hint" }, "Apps that pin their certificates fail through the proxy; use a build without pinning."));
  } else if (S.tab === "log") {
    title.textContent = "Log";
    const atBottom = body.scrollTop + body.clientHeight >= body.scrollHeight - 30;
    let pre = body.querySelector(".loglines");
    if (!pre) { pre = h("pre", { class: "loglines" }); replace(body, pre); }
    pre.textContent = S.log.join("\n") || "No output yet.";
    if (atBottom) body.scrollTop = body.scrollHeight;
  } else {
    title.textContent = "Details";
    const o = s.options;
    const on = (v) => (v ? "On" : "Off");
    replace(body, h("dl", { class: "kv" },
      h("dt", {}, "Test name"), h("dd", {}, s.name),
      h("dt", {}, "App"), h("dd", { class: "mono" }, s.bundleId),
      h("dt", {}, "iPhone"), h("dd", {}, deviceLine(s)),
      h("dt", {}, "UDID"), h("dd", { class: "mono" }, s.udid),
      h("dt", {}, "Launch timing"), h("dd", {}, o.launches ? `${o.launches} cold + ${o.launches} warm` : "Off"),
      h("dt", {}, "Screen video"), h("dd", {}, on(o.video)),
      h("dt", {}, "Device logs"), h("dd", {}, on(o.syslog)),
      h("dt", {}, "Crash reports"), h("dd", {}, on(o.crashlogs)),
      h("dt", {}, "API calls"), h("dd", {}, on(o.har)),
      h("dt", {}, "Time limit"), h("dd", {}, o.durationS ? fmt.duration(o.durationS) : "None"),
      h("dt", {}, "Results"), h("dd", { class: "mono" }, s.resultsFolder || "—")));
  }
}

async function renderOverlay() {
  const stage = document.getElementById("stage");
  if (!stage) return;
  let overlay = document.getElementById("s-overlay");
  const s = S.session;
  const show = s && ["done", "failed"].includes(s.phase) && !S.overlayClosed;
  if (!show) { if (overlay) overlay.remove(); return; }
  if (overlay && overlay.dataset.phase === s.phase && overlay.dataset.folder === (s.resultsFolder || "")) return;
  if (overlay) overlay.remove();
  overlay = h("div", { class: "result-overlay", id: "s-overlay", dataset: { phase: s.phase, folder: s.resultsFolder || "" } });
  stage.appendChild(overlay);
  const close = h("button", { class: "btn btn-ghost", onclick: () => { S.overlayClosed = true; overlay.remove(); } }, "Close");

  if (s.phase === "failed" && s.checksFailed && !s.cancelled) {
    const failed = s.checks.filter((c) => c.status === "fail");
    replace(overlay, h("div", { class: "result-card", role: "dialog", "aria-label": "Not ready to record" },
      h("div", { class: "head" }, h("div", { class: "badge bad" }, icon("alert")),
        h("div", {}, h("h2", {}, "Not ready to record"),
          h("div", { class: "muted" }, `${failed.length} check${failed.length === 1 ? "" : "s"} failed, so nothing was recorded. Fix ${failed.length === 1 ? "it" : "them"} and try again.`))),
      checkRows(s.checks, true),
      h("div", { class: "actions", style: "margin-top:16px" },
        h("button", { class: "btn btn-primary", onclick: retryTest }, icon("refresh"), "Try again"),
        h("a", { class: "btn", href: "#/live" }, "Back to Home"),
        close)));
    return;
  }
  if (s.phase === "failed") {
    replace(overlay, h("div", { class: "result-card", role: "dialog", "aria-label": "Test stopped" },
      h("div", { class: "head" }, h("div", { class: "badge bad" }, icon(s.cancelled ? "x" : "alert")),
        h("div", {}, h("h2", {}, s.cancelled ? "Test cancelled" : "The test did not finish"), h("div", { class: "muted" }, s.error || "See the log."))),
      s.cancelled ? h("p", { class: "muted", style: "margin:0 0 16px" }, "The phone is free again. Start a new test when you are ready.")
        : h("pre", { class: "loglines", style: "max-height:220px;margin-bottom:16px" }, S.log.slice(-12).join("\n") || "No output."),
      h("div", { class: "actions" },
        h("a", { class: "btn btn-primary", href: "#/live" }, "Back to Home"),
        s.resultsFolder ? h("a", { class: "btn", href: `/results/${encodeURIComponent(s.resultsFolder)}/`, target: "_blank", rel: "noopener" }, icon("folder"), "Partial results") : null,
        close)));
    return;
  }
  replace(overlay, h("div", { class: "result-card" }, h("div", { class: "empty" }, h("span", { class: "spinner" }))));
  let runs = [];
  try { runs = await loadRuns(true); } catch { /* shown below */ }
  const run = runs.find((r) => r.folder === s.resultsFolder);
  const previous = run ? runs.filter((r) => r.folder !== run.folder && r.app.bundleId === run.app.bundleId && (r.startTime || "") < (run.startTime || "")) : [];
  const a = run ? run.audits : {};
  const hl = run ? run.headline : {};
  const reportUrl = run && run.report ? `/results/${encodeURIComponent(run.folder)}/${run.report}` : null;
  replace(overlay, h("div", { class: "result-card", role: "dialog", "aria-label": "Report ready" },
    h("div", { class: "head" }, h("div", { class: "badge ok" }, icon("check")),
      h("div", {}, h("h2", {}, "The report is ready"),
        h("div", { class: "muted" }, `${fmt.duration(run ? run.durationS : s.elapsedS)} recorded · ${s.steps.length} step${s.steps.length === 1 ? "" : "s"}`))),
    run ? [
      h("div", { class: "tiles" },
        h("div", { class: "tile ok" }, h("small", {}, "Passed"), h("b", {}, a.passed)),
        h("div", { class: "tile warn" }, h("small", {}, "Warnings"), h("b", {}, a.warned)),
        h("div", { class: "tile bad" }, h("small", {}, "Failed"), h("b", {}, a.failed)),
        h("div", { class: "tile nm" }, h("small", {}, "Not measured"), h("b", {}, a.notMeasured))),
      h("div", { class: "metrics" },
        metric("Avg CPU", fmt.short(hl.cpuAvg, 1, "%")),
        metric("Avg memory", fmt.short(hl.memAvgMb, 0, "MB")),
        metric("FPS (active)", fmt.short(hl.fpsActive, 1)),
        metric("Slow frames", fmt.short(hl.slowFramePct, 2, "%")),
        metric("Cold start p50", fmt.short(hl.coldP50, 0, "ms")),
        metric("API requests", fmt.short(hl.requests, 0))),
      (run.problems || []).map((pr) => h("div", { class: "notice notice-warn", style: "margin-top:12px" }, icon("alert"),
        h("div", {}, h("b", {}, `${pr.name} missing: `), pr.reason))),
    ] : notice("warn", "alert", "The run's summary could not be read; open the results folder."),
    h("div", { class: "actions" },
      reportUrl ? h("a", { class: "btn btn-primary", href: reportUrl, target: "_blank", rel: "noopener" }, icon("report"), "Open report") : null,
      previous.length ? h("button", { class: "btn", onclick: () => { location.hash = `#/compare?b=${encodeURIComponent(previous[0].folder)}&r=${encodeURIComponent(run.folder)}&go=1`; } },
        icon("compare"), "Compare with previous run") : null,
      h("a", { class: "btn", href: "#/live" }, icon("plus"), "New test"),
      close)));
}

function metric(label, value) {
  return h("div", {}, h("span", {}, label), h("b", {}, value));
}

// ---------------------------------------------------------------- runs

function auditChips(a) {
  return h("div", { class: "audit-chips" },
    a.failed ? h("span", { class: "chip chip-bad", title: "Failed" }, `${a.failed} failed`) : null,
    a.warned ? h("span", { class: "chip chip-warn", title: "Warnings" }, `${a.warned} warn`) : null,
    h("span", { class: "chip chip-ok", title: "Passed" }, `${a.passed} passed`),
    a.notMeasured ? h("span", { class: "chip", title: "Not measured" }, `${a.notMeasured} n/m`) : null);
}

function previousOf(run, runs) {
  return runs.find((r) => r.folder !== run.folder && r.app.bundleId === run.app.bundleId && (r.startTime || "") < (run.startTime || ""));
}

function runsTable(runs) {
  const all = S.runs || runs;
  const sel = new Set(S.runsSelected);
  return h("table", { class: "grid" },
    h("thead", {}, h("tr", {},
      h("th", { style: "width:34px" }),
      h("th", {}, "Test"), h("th", {}, "App"), h("th", {}, "iPhone"), h("th", {}, "Date"),
      h("th", { class: "num" }, "Duration"), h("th", {}, "Results"),
      h("th", { class: "num" }, "CPU avg"),
      h("th", { class: "num" }, "Memory avg"),
      h("th", { class: "num" }, "FPS"),
      h("th", {}))),
    h("tbody", {}, runs.map((r) => {
      const prev = previousOf(r, all);
      return h("tr", { class: sel.has(r.folder) ? "selected" : "" },
        h("td", {}, h("input", { type: "checkbox", checked: sel.has(r.folder), "aria-label": `Select ${r.name}`,
          onchange: (e) => toggleRun(r.folder, e.target.checked) })),
        h("td", { class: "run-title", title: r.folder }, h("b", {}, r.name || r.folder),
          r.imported ? h("small", {}, "BrowserStack import") : null),
        h("td", {}, h("div", { style: "display:flex;gap:8px;align-items:center" },
          appIcon(r.app, "app-icon"), h("div", { class: "app-text", title: [r.app.bundleId, appVersion(r.app)].filter(Boolean).join("\n") }, h("div", { class: "app-name" }, r.app.name || r.app.bundleId || "—"),
            h("div", { class: "app-sub" }, appVersion(r.app))))),
        h("td", { class: "nowrap" }, h("div", {}, r.device.name || r.device.model || "—"), h("small", { class: "muted" }, r.device.osVersion ? `iOS ${r.device.osVersion}` : "")),
        h("td", { class: "nowrap" }, fmt.date(r.startTime)),
        h("td", { class: "num nowrap" }, fmt.duration(r.durationS)),
        h("td", {}, auditChips(r.audits)),
        h("td", { class: "num" }, fmt.short(r.headline.cpuAvg, 1, "%")),
        h("td", { class: "num" }, fmt.short(r.headline.memAvgMb, 0, "MB")),
        h("td", { class: "num" }, fmt.short(r.headline.fpsActive, 1)),
        h("td", {}, h("div", { class: "row-actions" },
          r.report ? h("a", { class: "btn btn-sm", href: `/results/${encodeURIComponent(r.folder)}/${r.report}`, target: "_blank", rel: "noopener" }, icon("external"), "Report") : null,
          prev ? h("a", { class: "btn btn-sm", href: `#/compare?b=${encodeURIComponent(prev.folder)}&r=${encodeURIComponent(r.folder)}&go=1`,
            title: `Compare with the previous run of this app: ${prev.name}`, "aria-label": `Compare with ${prev.name}` }, icon("compare")) : null)));
    })));
}

function toggleRun(folder, on) {
  S.runsSelected = S.runsSelected.filter((f) => f !== folder);
  if (on) S.runsSelected.push(folder);
  if (S.runsSelected.length > 2) S.runsSelected.shift();
  renderRunsBody();
}

async function renderRuns() {
  replace(view(), h("div", { class: "page" },
    h("div", { class: "page-head" },
      h("div", {}, h("h1", {}, "Runs"), h("p", {}, "Every test saved in the results folder, newest first. Tick two to compare them.")),
      h("button", { class: "btn", onclick: async () => { await loadRuns(true); renderRunsBody(); } }, icon("refresh"), "Refresh")),
    h("div", { id: "runs-body" }, h("div", { class: "empty" }, h("span", { class: "spinner" })))));
  try { await loadRuns(true); } catch (err) { replace(document.getElementById("runs-body"), notice("bad", "alert", err.message)); return; }
  renderRunsBody();
}

function renderRunsBody() {
  const box = document.getElementById("runs-body");
  if (!box) return;
  const runs = S.runs || [];
  if (!runs.length) {
    replace(box, h("div", { class: "card empty" }, icon("folder"), h("h2", {}, "No runs yet"),
      h("p", {}, "Finished tests appear here."), h("a", { class: "btn btn-primary", href: "#/live" }, "Start a test")));
    return;
  }
  const apps = [...new Map(runs.map((r) => [r.app.bundleId, r.app])).values()].filter((a) => a.bundleId);
  const f = S.runsFilter;
  const q = f.query.trim().toLowerCase();
  const shown = runs.filter((r) => (!f.app || r.app.bundleId === f.app)
    && (!q || `${r.name} ${r.folder} ${r.app.name} ${r.app.version} ${r.device.name}`.toLowerCase().includes(q)));
  const sel = S.runsSelected.map((folder) => runs.find((r) => r.folder === folder)).filter(Boolean);
  replace(box,
    h("div", { class: "filters" },
      h("select", { class: "select", "aria-label": "Filter by app", onchange: (e) => { f.app = e.target.value; renderRunsBody(); } },
        h("option", { value: "" }, "All apps"),
        apps.map((a) => h("option", { value: a.bundleId, selected: f.app === a.bundleId ? "selected" : null }, a.name || a.bundleId))),
      h("div", { class: "search" }, icon("search"),
        h("input", { class: "input", type: "search", placeholder: "Search runs", value: f.query, "aria-label": "Search runs",
          oninput: (e) => { f.query = e.target.value; renderRunsTableOnly(shownRuns()); } })),
      h("span", { class: "muted" }, `${shown.length} of ${runs.length}`)),
    h("div", { class: "card table-wrap", id: "runs-table" }, runsTable(shown)),
    sel.length ? h("div", { class: "selbar" },
      h("div", { class: "grow" }, sel.length === 1 ? `Selected: ${sel[0].name}. Tick one more to compare.` : `Compare “${sel[0].name}” with “${sel[1].name}”`),
      h("button", { class: "btn btn-ghost", style: "color:#cbd5e1", onclick: () => { S.runsSelected = []; renderRunsBody(); } }, "Clear"),
      h("button", { class: "btn btn-primary", disabled: sel.length < 2 ? true : null, onclick: () => {
        const [x, y] = [...sel].sort((p, q2) => (p.startTime || "").localeCompare(q2.startTime || ""));
        location.hash = `#/compare?b=${encodeURIComponent(x.folder)}&r=${encodeURIComponent(y.folder)}&go=1`;
      } }, icon("compare"), "Compare")) : null);
}

function shownRuns() {
  const f = S.runsFilter;
  const q = f.query.trim().toLowerCase();
  return (S.runs || []).filter((r) => (!f.app || r.app.bundleId === f.app)
    && (!q || `${r.name} ${r.folder} ${r.app.name} ${r.app.version} ${r.device.name}`.toLowerCase().includes(q)));
}

function renderRunsTableOnly(runs) {
  replace(document.getElementById("runs-table"), runsTable(runs));
}

// ---------------------------------------------------------------- compare

async function renderCompare() {
  const q = routeQuery();
  replace(view(), h("div", { class: "page" },
    h("div", { class: "page-head" },
      h("div", {}, h("h1", {}, "Compare runs"),
        h("p", {}, "Build to build: pick the older run as the baseline and the newer one to check. Changes under 5 % count as the same."))),
    h("div", { id: "cmp-body" }, h("div", { class: "empty" }, h("span", { class: "spinner" })))));
  let runs;
  try { runs = await loadRuns(true); } catch (err) { replace(document.getElementById("cmp-body"), notice("bad", "alert", err.message)); return; }
  const box = document.getElementById("cmp-body");
  if (runs.length < 2) {
    replace(box, h("div", { class: "card empty" }, icon("compare"), h("h2", {}, "Two runs are needed"),
      h("p", {}, "Run the same scenario on two builds, then compare them here.")));
    return;
  }
  const pick = { b: q.get("b") || "", r: q.get("r") || "" };
  if (!pick.r) pick.r = runs[0].folder;
  if (!pick.b) {
    const run = runs.find((x) => x.folder === pick.r);
    const prev = run && previousOf(run, runs);
    pick.b = prev ? prev.folder : (runs[1] || runs[0]).folder;
  }
  const label = (r) => `${r.app.name || r.app.bundleId || "?"} · ${r.name} · ${fmt.date(r.startTime)}`;
  const select = (key, aria) => h("select", { class: "select", "aria-label": aria, onchange: (e) => { pick[key] = e.target.value; } },
    runs.map((r) => h("option", { value: r.folder, selected: pick[key] === r.folder ? "selected" : null }, label(r))));
  const result = h("div", { id: "cmp-result" });
  const go = h("button", { class: "btn btn-primary", onclick: () => doCompare(pick, result, go) }, icon("compare"), "Compare");
  replace(box,
    h("div", { class: "card cmp-pickers" },
      h("label", { class: "field", style: "margin:0" }, h("span", {}, "Baseline (older build)"), select("b", "Baseline run")),
      h("div", { class: "cmp-arrow" }, "→"),
      h("label", { class: "field", style: "margin:0" }, h("span", {}, "Run to check (newer build)"), select("r", "Run to check")),
      go),
    result);
  if (q.get("go") === "1") doCompare(pick, result, go);
}

async function doCompare(pick, box, btn) {
  if (pick.b === pick.r) { toast("Choose two different runs.", true); return; }
  btn.disabled = true;
  replace(box, h("div", { class: "empty" }, h("span", { class: "spinner" }), h("p", {}, "Comparing and adding the comparison to the newer run's report…")));
  try {
    const res = await api("/api/compare", { body: { baseline: pick.b, run: pick.r } });
    S.runs = null;
    renderCompareResult(res, box);
  } catch (err) {
    replace(box, notice("bad", "alert", err.message));
  }
  btn.disabled = false;
}

function renderCompareResult(res, box) {
  const chip = { better: ["chip-ok", "Better"], worse: ["chip-bad", "Worse"], same: ["chip", "Same"], not_comparable: ["chip", "Not comparable"] };
  const differentApp = res.baseline && res.run && res.baseline.app.bundleId !== res.run.app.bundleId;
  const fmtDelta = (row) => {
    if (row.delta === null || row.delta === undefined) return "—";
    const sign = row.delta > 0 ? "+" : "";
    const pct = row.deltaPct === null || row.deltaPct === undefined ? "" : ` (${row.deltaPct > 0 ? "+" : ""}${row.deltaPct} %)`;
    return `${sign}${fmt.num(row.delta, 2)}${row.unit ? " " + row.unit : ""}${pct}`;
  };
  const ordered = [...res.rows].sort((x, y) => ({ worse: 0, better: 1, same: 2, not_comparable: 3 }[x.verdict] - { worse: 0, better: 1, same: 2, not_comparable: 3 }[y.verdict]));
  replace(box,
    differentApp ? notice("warn", "alert", "These runs are of different apps; the comparison is for reference only.") : null,
    h("div", { class: "cmp-summary" },
      h("span", { class: "chip chip-bad" }, `${res.counts.worse} worse`),
      h("span", { class: "chip chip-ok" }, `${res.counts.better} better`),
      h("span", { class: "chip" }, `${res.counts.same} same`),
      h("span", { style: "flex:1" }),
      h("a", { class: "btn btn-primary", href: `/results/${res.report.split("/").map(encodeURIComponent).join("/")}`, target: "_blank", rel: "noopener" },
        icon("report"), "Open report with comparison")),
    h("div", { class: "card table-wrap" }, h("table", { class: "grid" },
      h("thead", {}, h("tr", {},
        h("th", {}, "Metric"),
        h("th", { class: "num" }, `Baseline · ${res.baseline ? res.baseline.name : ""}`),
        h("th", { class: "num" }, `Run · ${res.run ? res.run.name : ""}`),
        h("th", { class: "num" }, "Change"), h("th", {}, "Verdict"))),
      h("tbody", {}, ordered.map((row) => h("tr", {},
        h("td", {}, row.name),
        h("td", { class: "num" }, fmt.short(row.baseline, 2, row.unit)),
        h("td", { class: "num" }, fmt.short(row.run, 2, row.unit)),
        h("td", { class: `num nowrap ${row.verdict === "worse" ? "delta-worse" : row.verdict === "better" ? "delta-better" : ""}` }, fmtDelta(row)),
        h("td", {}, h("span", { class: `chip ${chip[row.verdict][0]}` }, chip[row.verdict][1]))))))),
    h("p", { class: "hint" }, "Not comparable: one of the runs did not measure it."));
}

// ---------------------------------------------------------------- boot

window.addEventListener("hashchange", render);
render();
pollState().then(() => {
  // A reload while a test is running goes back to it; "Back to Home" later stays home.
  if (!S.booted && S.session && S.session.active && route() === "live") location.hash = "#/session";
  S.booted = true;
});
setInterval(pollState, 1000);
setInterval(() => { if (route() === "live" && !drawer) loadDevices(); }, 6000);
