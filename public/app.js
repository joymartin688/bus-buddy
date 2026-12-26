"use strict";
/* Bus Buddy app. All numbers come from the server; this file only draws them. */

const $ = (q, el = document) => el.querySelector(q);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ic = n => `<svg class="ic" aria-hidden="true"><use href="#i-${n}"/></svg>`;
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const store = {
  get(k, d) { try { const v = JSON.parse(localStorage.getItem("bb." + k)); return v ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem("bb." + k, JSON.stringify(v)); } catch { /* private mode */ } },
};

let theme = store.get("theme", "bright");
function setTheme(t) { theme = t; store.set("theme", t); document.documentElement.dataset.theme = t; $("meta[name=theme-color]").content = css("--panel"); }
setTheme(theme);
let D = null;                 // stops, lines, road shapes, account
let live = { buses: [], news: [], unread: 0 };
let clock = { now: 0, at: 0, speed: 1 };
let since = -1, online = true;
let page = { name: "", parts: [] }, drawn = 0, timer = 0;
const S = {                   // what the rider picked
  stop: store.get("stop", 1), line: "", here: null,
  from: store.get("from", 1), to: store.get("to", 7), walk: store.get("walk", 5), after: 0,
  options: null, open: 0, dline: "B1", ddir: 0, dmode: "sim",
};

const name = id => D.stops[id].name;
const line = code => D.lines.find(l => l.code === code);
const tint = code => line(code)[theme === "dark" ? "color" : "bright"];
const now = () => clock.now + (performance.now() - clock.at) / 1000 * clock.speed;
const time = t => new Date(t * 1000).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: "Asia/Kolkata" }).toLowerCase().replace(/\s/g, "\u00a0");
const mins = t => Math.max(0, Math.floor((t - now()) / 60 + 0.25));
const span = m => m < 60 ? m + " min" : Math.floor(m / 60) + " h" + (m % 60 ? " " + m % 60 + " min" : "");
const badge = (code, big) => `<span class="badge${big ? " big" : ""}" style="background:${tint(code)}">${code}</span>`;
const tag = d => d >= 2 ? `<span class="tag ${d >= 10 ? "bad" : "late"}">${d} min late</span>` : d <= -2 ? `<span class="tag ok">${-d} min early</span>` : `<span class="tag ok">On time</span>`;
const crowd = (n, words = true) => `<span class="crowd c${n}" title="${D.crowd[n]}">${[0, 1, 2].map(i => `<b class="${i <= n ? "on" : ""}"></b>`).join("")}${words ? `<span>${D.crowd[n]}</span>` : ""}</span>`;
const etaBlock = t => { const m = mins(t); return m < 1 ? "<b>Due</b>" : m < 60 ? `<b class="num">${m}<small>min</small></b>` : `<b class="num" style="font-size:20px">${time(t)}</b>`; };
const options = sel => D.stops.map(s => [s.name, s.id]).sort().map(([n, i]) => `<option value="${i}"${i === sel ? " selected" : ""}>${esc(n)}</option>`).join("");
const tripLink = (id, stop, dest) => `#trip/${id}/${stop ?? ""}/${dest ?? ""}`;

async function api(path, body) {
  let r;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), path === "init" ? 60000 : 15000);
  try {
    r = await fetch("api/" + path, body === undefined ? { signal: controller.signal, cache: "no-store" } : { signal: controller.signal, method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await r.json();
    if (r.ok) return data;
    r = data;
  } catch {
    throw new Error("Bus Buddy is unreachable. Check your connection and retry.");
  } finally { clearTimeout(timeout); }
  throw new Error(r.error || "Something went wrong.");
}
const setClock = c => { clock = { now: c.now, speed: c.speed, traffic: c.traffic, at: performance.now() }; };

function toast(title, body = "", kind = "", href = "") {
  const t = document.createElement(href ? "a" : "div");
  if (href) t.href = href;
  t.className = "toast " + kind;
  t.innerHTML = `<b>${esc(title)}</b>${esc(body)}`;
  $("#toasts").append(t);
  while ($("#toasts").children.length > 3) $("#toasts").firstChild.remove();
  setTimeout(() => t.remove(), href ? 9000 : 4000);
}
const fail = e => toast(e.message, "", "err2");

/* ---------- map ---------- */
const map = L.map("map", { zoomControl: false, attributionControl: true }).setView([11.0168, 76.9674], 12);
map.attributionControl.setPrefix("");
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, className: "tiles", attribution: 'Â© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' }).addTo(map);
const roads = L.layerGroup().addTo(map), dots = L.layerGroup().addTo(map), marks = new Map();
let follow = false, focus = null;
map.on("dragstart", () => { follow = false; });

/* The line shown alone on a trip or journey; everything else is dimmed or hidden. */
function drawLines() {
  roads.clearLayers(); dots.clearLayers();
  const codes = focus ? focus.lines : S.line ? [S.line] : D.lines.map(l => l.code);
  for (const c of codes) L.polyline(D.roads[c], { color: tint(c), weight: focus || S.line ? 6 : 4, opacity: focus || S.line ? 0.95 : 0.7, interactive: false }).addTo(roads);
  const ids = new Set(codes.flatMap(c => line(c).stops));
  for (const id of ids) {
    const s = D.stops[id], on = focus ? focus.stops.includes(id) : id === S.stop;
    const m = L.circleMarker([s.lat, s.lon], { radius: on ? 8 : 5, color: on ? css("--gt") : css("--dot"), weight: on ? 4 : 2, fillColor: css("--bg"), fillOpacity: 1 }).addTo(dots);
    m.bindTooltip(esc(s.name), { permanent: on, direction: "top", offset: [0, -6] });
    m.on("click", () => { S.stop = id; store.set("stop", id); if (page.name === "track") { S.here = null; drawLines(); refresh(true); } else go("#track"); });
  }
  if (S.here && !focus) L.circleMarker(S.here, { radius: 8, color: "#fff", weight: 3, fillColor: "#00e5ff", fillOpacity: 1 }).bindTooltip("You").addTo(dots);
  drawBuses();
}
function drawBuses() {
  const show = live.buses.filter(b => focus ? (focus.trip ? b.id === focus.trip : focus.trips.includes(b.id)) : !S.line || b.line === S.line);
  const keep = new Set(show.map(b => b.id));
  for (const [id, m] of marks) if (!keep.has(id)) { m.remove(); marks.delete(id); }
  for (const b of show) {
    let m = marks.get(b.id);
    if (m && m.selected !== Boolean(focus && focus.trip === b.id)) {
      m.remove(); m = null;
    }
    if (!m) {
      const sel = focus && focus.trip === b.id;
      m = L.marker([b.lat, b.lon], { icon: L.divIcon({ className: "", iconSize: sel ? [40, 28] : [28, 20], html: `<div class="bm${sel ? " sel" : ""}" style="background:${tint(b.line)};height:100%">${b.line}</div>` }), zIndexOffset: sel ? 900 : 0, keyboard: false }).addTo(map);
      m.on("click", () => { go(tripLink(b.id)); });
      m.bindTooltip("", { direction: "top", offset: [0, -10] });
      m.at = m.from = m.goal = [b.lat, b.lon];
      m.selected = Boolean(sel); marks.set(b.id, m);
    }
    m.setOpacity(b.stale ? 0.5 : 1);
    m.setTooltipContent(`${b.stale ? "Last known" : b.source === "gps" ? "GPS" : "Demo"} · ${b.line} to ${esc(name(b.to))}, next ${esc(name(b.next))}`);
    m.from = m.at; m.goal = [b.lat, b.lon]; m.t0 = performance.now();
  }
}
function animate(t) {
  for (const m of marks.values()) {
    const u = Math.min(1, (t - m.t0) / 2000);
    const p = [m.from[0] + (m.goal[0] - m.from[0]) * u, m.from[1] + (m.goal[1] - m.from[1]) * u];
    if (p[0] !== m.at[0] || p[1] !== m.at[1]) { m.at = p; m.setLatLng(p); }
  }
  requestAnimationFrame(animate);
}
function centre() {
  map.invalidateSize({ animate: false });
  if (focus && focus.trip) {
    const b = T && T.id === focus.trip && T.state === "running" ? T : null, pts = focus.stops.map(i => [D.stops[i].lat, D.stops[i].lon]);
    if (b) pts.push([b.lat, b.lon]);
    follow = true;
    if (pts.length) map.fitBounds(L.latLngBounds(pts), { padding: [50, 50], maxZoom: 14, animate: false });
  } else if (focus) map.fitBounds(L.latLngBounds(focus.stops.map(i => [D.stops[i].lat, D.stops[i].lon])), { padding: [40, 50], maxZoom: 14, animate: false });
  else if (S.line) map.fitBounds(L.latLngBounds(D.roads[S.line]), { padding: [30, 50], animate: false });
  else map.setView(S.here || [D.stops[S.stop].lat, D.stops[S.stop].lon], 12, { animate: false });
}
$("#recenter").onclick = centre;
addEventListener("resize", () => map.invalidateSize());

/* ---------- pages ----------
   Each page is { full, live(), html(), title }. `live` parts are redrawn on every refresh
   but only when their HTML changed, so forms and scroll position stay put. */
const pages = {};
function put(id, html) { const el = document.getElementById(id); if (el && el.last !== html) { el.last = html; el.innerHTML = html; } }
const pressed = v => `aria-pressed="${!!v}"`;

pages.track = {
  title: "Track",
  html: () => `<h1 style="position:absolute;clip-path:inset(50%)">Live buses</h1><div id="news"></div>
    <div class="row" style="margin-bottom:14px"><div class="grow"><label for="stop">Buses from</label><select id="stop">${options(S.stop)}</select></div>
    <button class="round" id="locate" aria-label="Use my nearest stop" style="align-self:flex-end;margin-bottom:2px">${ic("target")}</button></div>
    <div class="chips" id="lines" style="flex-wrap:nowrap;overflow-x:auto;margin:0 -16px;padding:0 16px 4px"></div><div id="board"></div>
    <p class="mut sm" style="margin-top:16px">Buses are simulated for this prototype, except when a driver shares a phone's GPS.</p>`,
  ready() {
    $("#stop").onchange = e => { S.stop = +e.target.value; store.set("stop", S.stop); S.here = null; drawLines(); centre(); refresh(true); };
    $("#locate").onclick = () => locate(near => { S.stop = near[0].stop; $("#stop").value = S.stop; drawLines(); centre(); refresh(true); });
  },
  async live() {
    const stop = S.stop, { board } = await api("board?stop=" + stop);
    if (page.name !== "track" || stop !== S.stop) return;
    put("news", live.news.slice(0, 2).map(newsRow).join(""));
    const codes = D.lines.filter(l => l.stops.includes(stop)).map(l => l.code);
    if (S.line && !codes.includes(S.line)) { S.line = ""; drawLines(); }
    put("lines", `<button class="chip" data-line="" ${pressed(!S.line)}>All</button>` + codes.map(c => `<button class="chip" data-line="${c}" ${pressed(S.line === c)} style="white-space:nowrap">${c} ${esc(line(c).name.replace(" Line", ""))}</button>`).join(""));
    const rows = board.filter(g => !S.line || g.line === S.line);
    put("board", rows.map(g => {
      const b = g.buses[0];
      return `<a class="arr" href="${tripLink(b.trip, stop)}">${badge(g.line)}<span class="grow"><b class="to">${esc(name(g.to))}</b><span class="meta">${tag(b.delay)}${crowd(b.crowd)}<small>${b.source === "gps" ? "Phone GPS" : "Simulated"}</small></span></span><span class="eta">${etaBlock(b.eta)}${g.buses[1] ? `<small class="num">then ${g.buses.slice(1, 3).map(x => mins(x.eta)).join(", ")} min</small>` : ""}</span></a>`;
    }).join("") || `<p class="empty">No buses leave ${esc(name(stop))} in the next 2 hours.</p>`);
  },
};
const newsRow = n => `<a class="news" href="${tripLink(n.trip)}">${ic("warn")}<span><b>${n.line} to ${esc(name(n.to))}: ${esc(n.reason.toLowerCase())}</b><br>Driver reported ${Math.max(1, Math.round(n.minutes))} min near ${esc(name(n.near))} at ${time(n.at)}</span></a>`;

function locate(done) {
  if (!navigator.geolocation || !isSecureContext) return toast("Location is not available here", "Pick your stop from the list instead.", "err2");
  navigator.geolocation.getCurrentPosition(async p => {
    try {
      const { near } = await api(`near?lat=${p.coords.latitude}&lon=${p.coords.longitude}`);
      if (near[0].km > 60) return toast("You are outside the Coimbatore area", "Pick a stop from the list instead.", "err2");
      S.here = [p.coords.latitude, p.coords.longitude];
      done(near);
    } catch (e) { fail(e); }
  }, () => toast("Could not get your location", "Allow location access, or pick a stop from the list.", "err2"), { timeout: 10000, enableHighAccuracy: true });
}

pages.nearby = {
  title: "Nearby",
  html: () => `<h1>Nearby stops</h1><div class="row" style="margin:14px 0"><div class="grow"><label for="area">Stops close to</label><select id="area">${S.here ? `<option value="me" selected>My location</option>` : ""}${options(S.here ? -1 : S.stop)}</select></div>
    <button class="round" id="locate" aria-label="Use my location" style="align-self:flex-end;margin-bottom:2px">${ic("target")}</button></div><div id="near"></div>`,
  ready() {
    $("#area").onchange = e => { if (e.target.value !== "me") { S.here = null; S.stop = +e.target.value; store.set("stop", S.stop); } drawLines(); centre(); refresh(true); };
    $("#locate").onclick = () => locate(() => { show(); });
  },
  async live() {
    const at = S.here || [D.stops[S.stop].lat, D.stops[S.stop].lon];
    const { near } = await api(`near?lat=${at[0]}&lon=${at[1]}`);
    if (page.name !== "nearby" || at.join() !== (S.here || [D.stops[S.stop].lat, D.stops[S.stop].lon]).join()) return;
    put("near", near.map(n => `<div class="card"><div class="row"><b class="grow" style="font-size:18px">${esc(name(n.stop))}</b><span class="mut sm num">${n.km < 0.05 ? "here" : n.km.toFixed(1) + " km" + (n.walk <= 45 ? `, ${n.walk} min walk` : "")}</span></div>
      ${n.board.map(g => `<a class="arr" style="padding:9px 0" href="${tripLink(g.buses[0].trip, n.stop)}">${badge(g.line)}<b class="to grow">${esc(name(g.to))}</b><span class="eta">${etaBlock(g.buses[0].eta).replace("<b", `<b style="font-size:20px"`)}</span></a>`).join("")}
      <button class="link" data-from="${n.stop}">Plan a trip from here</button></div>`).join(""));
  },
};

/* ---------- one bus ---------- */
let T = null;
pages.trip = {
  title: "Bus", cls: "trip",
  html: () => `<div id="t-head"></div><div id="t-main"></div>
    <div id="t-alerts"></div><h2>Stops</h2><p class="mut sm" style="margin:-6px 0 8px">Tap a stop to see when the bus reaches it.</p><div id="t-stops"></div>
    <div id="t-crowd"></div><div id="t-rate"></div>`,
  async live() {
    const [id, stop, dest] = page.args;
    const t = await api(`trip?id=${encodeURIComponent(id)}&stop=${stop || ""}&dest=${dest || ""}`);
    if (page.name !== "trip" || page.args[0] !== id || (page.args[1] || "") !== (stop || "") || (page.args[2] || "") !== (dest || "")) return;
    T = t;
    const k = t.stops.findIndex(s => s.id === t.stop), me = t.stops[k], m = mins(me.eta), col = tint(t.line);
    if (!focus || focus.trip !== id || focus.stops.join() !== [t.stop, t.dest].filter(x => x !== null).join()) {
      const fresh = !focus || focus.trip !== id;
      focus = { trip: id, lines: [t.line], stops: [t.stop, t.dest].filter(x => x !== null) };
      drawLines(); if (fresh) centre();
    }
    put("t-head", `<div class="row"><button class="round" data-back aria-label="Back">${ic("back")}</button>${badge(t.line, 1)}<div class="grow"><h1 style="font-size:21px">to ${esc(name(t.to))}</h1><p class="mut sm">${t.quiet ? "GPS paused · Last known location" : t.source === "gps" ? "Live from the driver's phone" : t.driver ? "Driver on duty, simulated position" : "Simulated position"}</p></div></div>`);
    let hero;
    if (t.state === "done") hero = `<div class="hero"><div><div class="big word">Trip ended</div><p class="mut" style="margin-top:10px">Pick another bus from the list.</p></div></div>`;
    else if (t.quiet && !me.passed) hero = '<div class="hero"><b>Waiting for a new GPS position</b></div>';
    else if (me.passed) hero = `<div class="hero"><div><div class="big word">Left</div><p style="margin-top:10px">Passed ${esc(name(t.stop))} at <b class="num">${time(me.eta)}</b></p></div><div style="text-align:right">${crowd(t.crowd.level)}</div></div>`;
    else hero = `<div class="hero"><div><div class="big num${m < 1 ? " word" : ""}">${m < 1 ? "Due" : m < 60 ? m + "<small>min</small>" : span(m)}</div><p style="margin-top:12px">at ${esc(name(t.stop))}, <b class="num">${time(me.eta)}</b></p></div>
      <div style="text-align:right;display:grid;gap:6px;justify-items:end">${tag(t.delay)}${crowd(t.crowd.level)}<span class="mut sm">${clock.traffic} traffic</span></div></div>`;
    const quiet = t.quiet ? `<div class="news" style="margin-top:12px">${ic("warn")}<span>The driver's phone last sent a location ${span(Math.max(1, Math.round(t.quiet / 60)))} ago. Arrival predictions and reminders are paused until GPS returns.</span></div>` : "";
    const why = !t.quiet && t.state !== "done" && t.delay >= 5 && !me.passed ? `<div class="news" style="margin-top:12px">${ic("warn")}<span><b>${t.delay} min late${t.reason ? ": " + esc(t.reason.toLowerCase()) : ""}</b><br>Timetable said ${time(me.sched)}. ${t.held ? "The bus is waiting now." : "Now expected " + time(me.eta) + "."}</span></div>` : "";
    const o = t.better, alt = o ? `<a class="news good" href="${tripLink(o.trip, t.stop, o.changes ? null : o.end)}">${ic("swap")}<span><b>${o.line} to ${esc(name(o.to))} ${o.sooner >= 2 ? `gets you there ${o.sooner} min sooner` : "has more room"}</b><br>Leaves ${time(o.eta)}, reaches ${esc(name(o.end))} ${time(o.arrive)}${o.changes ? `, with ${o.changes} change` : ""}</span></a>` : "";
    const nx = t.others.length > 1 || (t.others[0] && t.others[0].trip !== id) ? `<div class="next3">${t.others.slice(0, 3).map(b => `<a href="${tripLink(b.trip, t.stop, t.dest)}" ${b.trip === id ? 'aria-current="true"' : ""}><span class="num">${mins(b.eta) < 1 ? "Due" : mins(b.eta)}</span><small>${mins(b.eta) < 1 ? "now" : "min"}</small></a>`).join("")}</div>` : "";
    put("t-main", hero + quiet + why + alt + nx);

    const has = (kind, n) => t.alerts.find(a => a.kind === kind && (kind === "getoff" || a.stop === t.stop) && (n === undefined || a.minutes === n));
    const left = (me.eta - now()) / 60, after = t.stops.slice(k + 1).filter(s => !s.passed), off = has("getoff");
    put("t-alerts", t.quiet || t.state === "done" ? "" : (me.passed ? "" : `<h2>Tell me when it is this close to ${esc(name(t.stop))}</h2>
      <div class="circles">${[2, 5, 10, 15, 20].map(n => { const a = has("arrive", n); return `<button data-arrive="${n}" ${pressed(a)} ${!a && left <= n ? "disabled" : ""} aria-label="${n} minutes away">${n}<small>min</small></button>`; }).join("")}</div>
      <button class="btn alt" style="margin-top:14px" data-follow ${pressed(t.following)}>${ic(t.following ? "check" : "bell")}${t.following ? "Delay alerts are on for this bus" : "Tell me if this bus is delayed"}</button>`)
      + (after.length ? `<h2>Remind me to get off</h2>${off ? `<div class="row card"><span class="grow">Reminder set for <b>${esc(name(off.stop))}</b>, ${off.minutes} min before</span><button class="round" data-cancel="${off.id}" aria-label="Remove the get-off reminder">${ic("x")}</button></div>`
        : `<div class="chips">${after.map(s => `<button class="chip" data-off="${s.id}">${esc(name(s.id))}</button>`).join("")}</div>`}` : ""));

    put("t-stops", `<ol class="tl" style="--lc:${col}">${t.stops.map((s, j) => {
      const late = Math.round((s.eta - s.sched) / 60), here = t.state === "running" && j === t.i;
      return `<li class="${s.passed ? "gone" : ""} ${s.id === t.stop ? "me" : ""}"><button data-stop="${s.id}" ${j === t.stops.length - 1 ? "disabled style='color:inherit;cursor:default'" : ""}><span class="${s.passed ? "gone" : ""}"><b>${esc(name(s.id))}</b>${s.id === t.stop ? "<em>Your stop</em>" : s.id === t.dest ? "<em>Get off here</em>" : ""}</span><span class="num" style="white-space:nowrap">${!t.quiet && !s.passed && late >= 2 ? `<s>${time(s.sched)}</s>` : ""}${t.quiet && !s.passed ? "—" : time(s.eta)}</span></button>${here && !t.quiet ? `<div class="here">${ic("bus")}${t.f === 0 ? "Bus is here" : "Bus is on this stretch"}</div>` : ""}</li>`;
    }).join("")}</ol>`);
    put("t-crowd", t.state !== "running" ? "" : `<h2>On this bus? How full is it?</h2><div class="seg">${D.crowd.map((c, i) => `<button data-crowd="${i}" ${pressed(t.crowd.from === "riders" && t.crowd.level === i)}>${["Seats", "Standing", "Very full"][i]}</button>`).join("")}</div><p class="mut sm" style="margin-top:8px">${t.crowd.from === "riders" ? `Based on ${t.crowd.count} rider ${t.crowd.count > 1 ? "reports" : "report"}.` : "Showing an estimate until a rider reports."}</p>`);
    if (!$("#rc") || !document.activeElement || document.activeElement.id !== "rc") put("t-rate", t.stops[0].passed || t.state === "done" ? `<h2>How was your trip?</h2><div class="stars" role="group" aria-label="Rating">${[1, 2, 3, 4, 5].map(n => `<button data-star="${n}" class="${n <= t.myRating ? "on" : ""}" aria-label="${n} star${n > 1 ? "s" : ""}">â˜…</button>`).join("")}</div>${t.myRating ? `<label for="rc" style="margin-top:8px">Add a comment (optional)</label><div class="row"><input id="rc" maxlength="400" class="grow"><button class="btn" style="width:auto" data-comment>Send</button></div>` : ""}${t.rating ? `<p class="mut sm" style="margin-top:8px">${t.line} is rated ${t.rating} out of 5 from ${t.ratings} ${t.ratings > 1 ? "ratings" : "rating"}.</p>` : ""}` : "");
    if (follow) { const b = live.buses.find(x => x.id === id); if (b && !map.getBounds().pad(-0.15).contains([b.lat, b.lon])) map.panTo([b.lat, b.lon]); }
  },
};
async function act(path, body, done) {
  try { const r = await api(path, body); if (done) done(r); await refresh(true); return r; } catch (e) { fail(e); refresh(true); }
}

/* ---------- planner ---------- */
pages.plan = {
  title: "Plan",
  html: () => `<h1>Plan a journey</h1><div class="card" style="margin:14px 0"><div class="ft"><div style="display:grid;gap:10px"><div><label for="pf">From</label><select id="pf">${options(S.from)}</select></div><div><label for="pt">To</label><select id="pt">${options(S.to)}</select></div></div>
      <button class="round" id="swap" aria-label="Swap from and to">${ic("swap")}</button></div>
    <div class="row" style="margin-top:10px"><div class="grow"><label for="pw">Walk to the stop</label><select id="pw">${[0, 5, 10, 15, 20, 30].map(n => `<option value="${n}"${n === S.walk ? " selected" : ""}>${n} min</option>`).join("")}</select></div>
    <div class="grow"><label for="pa">Leave</label><select id="pa">${[[0, "Now"], [30, "In 30 min"], [60, "In 1 hour"], [120, "In 2 hours"], [240, "In 4 hours"]].map(([v, l]) => `<option value="${v}"${v === S.after ? " selected" : ""}>${l}</option>`).join("")}</select></div></div></div><div id="opts" aria-live="polite"></div>`,
  ready() {
    const read = () => { S.from = +$("#pf").value; S.to = +$("#pt").value; S.walk = +$("#pw").value; S.after = +$("#pa").value; ["from", "to", "walk"].forEach(k => store.set(k, S[k])); S.open = 0; S.options = null; focus = null; refresh(true).then(centre); };
    for (const id of ["pf", "pt", "pw", "pa"]) $("#" + id).onchange = read;
    $("#swap").onclick = () => { const a = $("#pf").value; $("#pf").value = $("#pt").value; $("#pt").value = a; read(); };
  },
  every: 10,
  async live() {
    const key = [S.from, S.to, S.walk, S.after].join();
    if (S.from === S.to) { S.options = []; put("opts", `<p class="empty">Pick two different stops.</p>`); return; }
    const { options: o } = await api(`plan?from=${S.from}&to=${S.to}&walk=${S.walk}&after=${S.after}`);
    if (page.name !== "plan" || key !== [S.from, S.to, S.walk, S.after].join()) return;
    // Keep the opened option open even if the order changed.
    const sig = j => j.legs.map(l => l.trip + l.on).join(), was = S.options && S.options[S.open] && sig(S.options[S.open]);
    S.options = o;
    if (was) { const i = o.findIndex(j => sig(j) === was); S.open = i >= 0 ? i : S.open < 0 ? -1 : 0; }
    drawOptions();
  },
};
function drawOptions() {
  const o = S.options || [];
  put("opts", o.map((j, i) => {
    const lv = mins(j.leaveHome), late = Math.max(...j.legs.map(l => l.delay));
    return `<div class="card opt"><button data-open="${i}" aria-expanded="${S.open === i}"><span class="top"><span><span class="lv num">${lv < 1 ? "Leave now" : lv < 60 ? `Leave in ${lv} min` : "Leave at " + time(j.leaveHome)}</span><br><span class="num mut">Bus ${time(j.leave)}, arrive <b style="color:var(--ink)">${time(j.arrive)}</b></span></span><span style="text-align:right">${j.tag ? `<span class="pick">${j.tag}</span><br>` : ""}<span class="mut sm">${span(Math.round((j.arrive - j.leaveHome) / 60))}</span></span></span>
      <span class="chain">${j.legs.map(l => badge(l.line)).join(ic("back").replace('class="ic"', 'class="ic" style="transform:scaleX(-1)"'))}<span class="grow"></span>${late >= 5 ? tag(late) : ""}${crowd(j.crowd)}</span></button>
      ${S.open === i ? `<div class="legs">${S.walk ? `<div class="step">${ic("walk")}<span>Leave at <b class="num" style="color:var(--ink)">${time(j.leaveHome)}</b> and walk ${S.walk} min to ${esc(name(j.legs[0].from_stop))}</span></div>` : ""}
        ${j.legs.map((l, n) => `${n ? `<div class="step">${ic("swap")}<span>Change at ${esc(name(l.from_stop))}, ${Math.round((l.leave - j.legs[n - 1].arrive) / 60)} min to spare</span></div>` : ""}<div class="leg" style="--lc:${tint(l.line)}"><div class="row">${badge(l.line)}<b class="grow">to ${esc(name(l.to))}</b><a href="${tripLink(l.trip, l.from_stop, l.to_stop)}">Track</a></div><p style="margin-top:8px"><b class="num">${time(l.leave)}</b> ${esc(name(l.from_stop))}</p><p class="mut sm">${l.stops.length - 1} ${l.stops.length === 2 ? "stop" : "stops"}, ${span(Math.round((l.arrive - l.leave) / 60))}</p><p><b class="num">${time(l.arrive)}</b> ${esc(name(l.to_stop))}</p></div>`).join("")}
        <button class="btn" data-journey="${i}">${ic("bell")}Set alerts for this journey</button><p class="mut sm" style="margin-top:8px">You get told when each bus is close, if it is delayed, and when to get off.</p></div>` : ""}</div>`;
  }).join("") || (S.options ? `<p class="empty">No buses found for this trip. Try a different time.</p>` : `<p class="empty">Looking for buses.</p>`));
  const j = o[S.open] || o[0];
  if (page.name === "plan" && j) {
    const f = { trips: j.legs.map(l => l.trip), lines: [...new Set(j.legs.map(l => l.line))], stops: [S.from, ...j.legs.map(l => l.to_stop)] };
    const same = focus && JSON.stringify(focus) === JSON.stringify(f);
    if (!same) { const first = !focus; focus = f; drawLines(); if (first) centre(); }
  }
}

/* ---------- alerts ---------- */
pages.alerts = {
  title: "Alerts", full: true,
  html: () => `<h1>Alerts</h1><div id="perm"></div><div id="al"></div>`,
  async live() {
    const r = await api("alerts");
    if (page.name !== "alerts") return;
    const canAsk = "Notification" in window && isSecureContext && Notification.permission === "default";
    put("perm", canAsk ? `<button class="btn alt" data-perm style="margin-top:14px">${ic("bell")}Show alerts even when I'm in another tab</button>` : "");
    put("al", `<h2>Waiting to go off</h2>${r.alerts.map(a => `<div class="item">${badge(a.line)}<a class="grow" style="color:inherit;text-decoration:none" href="${tripLink(a.trip, a.kind === "arrive" ? a.stop : null, a.kind === "getoff" ? a.stop : null)}"><b>${a.kind === "getoff" ? "Get off at" : "Arriving at"} ${esc(name(a.stop))}</b><br><span class="mut sm num">${a.minutes} min before. Bus due ${time(a.eta)}</span></a><button class="round" data-cancel="${a.id}" aria-label="Remove alert">${ic("x")}</button></div>`).join("") || `<p class="empty">No alerts yet. Open a bus and tap how many minutes ahead you want to know.</p><a class="btn alt" href="#track">See buses</a>`}
      ${live.news.length ? `<h2>Reported by drivers</h2>${live.news.map(newsRow).join("")}` : ""}
      ${r.notes.length ? `<h2>Earlier</h2>${r.notes.map(n => `<a class="note ${n.kind} ${n.seen ? "" : "new"}" href="${tripLink(n.trip, n.kind === "getoff" ? null : n.stop, n.kind === "getoff" ? n.stop : null)}">${ic({ delay: "warn", getoff: "pin", ok: "check", here: "bus" }[n.kind] || "bell")}<span class="grow"><b>${esc(n.title)}</b><br><span class="mut">${esc(n.body)}</span></span><span class="mut sm num">${time(n.at)}</span></a>`).join("")}` : ""}`);
    if (live.unread) { live.unread = 0; nav(); api("seen", {}).catch(() => {}); }
  },
};
let audio = null;
addEventListener("pointerdown", () => { try { audio = audio || new AudioContext(); audio.resume(); } catch { /* no sound */ } }, { passive: true });
function beep() {
  if (!audio || audio.state !== "running") return;
  [0, 0.22].forEach(d => { const o = audio.createOscillator(), g = audio.createGain(); o.frequency.value = 880; g.gain.setValueAtTime(0.18, audio.currentTime + d); g.gain.exponentialRampToValueAtTime(0.001, audio.currentTime + d + 0.18); o.connect(g).connect(audio.destination); o.start(audio.currentTime + d); o.stop(audio.currentTime + d + 0.2); });
}
function announce(n) {
  const href = tripLink(n.trip, n.kind === "getoff" ? null : n.stop, n.kind === "getoff" ? n.stop : null);
  beep();
  try { navigator.vibrate && navigator.vibrate(200); } catch { /* not supported */ }
  if (document.hidden && "Notification" in window && Notification.permission === "granted") try { new Notification(n.title, { body: n.body, icon: "icon.svg" }); } catch { /* phones need an installed app */ }
  if (n.kind === "getoff") {
    $("#modal").innerHTML = `<div class="over" role="alertdialog" aria-labelledby="gt">${ic("pin")}<h1 id="gt">${esc(n.title)}</h1><p>${esc(n.body)}</p><button class="btn" id="got">Got it</button></div>`;
    $("#got").focus(); $("#got").onclick = () => { $("#modal").innerHTML = ""; };
  } else toast(n.title, n.body, n.kind, href);
}
function askPermission() { try { if ("Notification" in window && isSecureContext && Notification.permission === "default") Notification.requestPermission(); } catch { /* not supported */ } }

/* ---------- account ---------- */
pages.me = {
  title: "Me", full: true,
  html: () => {
    const u = D.user;
    return `<h1>${u ? "Hi, " + esc(u.name.split(" ")[0]) : "Your account"}</h1>
    ${u ? `<p class="mut">${esc(u.email)}</p>` : `<p class="mut" style="margin:6px 0 14px">Alerts work without an account. Log in to keep them on every device you use.</p><div class="row"><a class="btn" href="#login">Log in</a><a class="btn alt" href="#register">Register</a></div>`}
    ${u && u.role === "driver" ? `<a class="btn" style="margin-top:16px" href="#driver">${ic("bus")}Open driver mode</a>` : ""}
    <h2>Safety</h2><a class="item" href="#sos">${ic("phone")}<span class="grow"><b>Emergency help</b><br><span class="mut sm">Call 112 or message someone you trust</span></span></a>
    ${u ? `<form id="contact" style="margin-top:14px"><div class="row"><div class="grow"><label for="cn">Trusted contact</label><input id="cn" maxlength="60" value="${esc(u.contactName)}" placeholder="Name" autocomplete="off"></div><div class="grow"><label for="cp">Their phone</label><input id="cp" type="tel" maxlength="20" value="${esc(u.contactPhone)}" autocomplete="off"></div></div><button class="btn alt" style="margin-top:10px">Save contact</button></form>` : ""}
    <h2>Look</h2><div class="seg" id="look"></div>
    <h2>Demo clock</h2><p class="mut sm" style="margin-bottom:8px">Speeds up every bus so you can show a whole trip and its alerts in a minute.</p><div class="seg" id="speed"></div><p class="mut sm num" id="clk" style="margin-top:8px"></p>
    <h2>About</h2><a class="item" href="#about">${ic("bus")}<span class="grow"><b>What this prototype does</b><br><span class="mut sm">Features sorted by the How Now Wow matrix</span></span></a>
    ${u ? `<button class="btn alt" style="margin-top:22px" data-logout>Log out</button>` : ""}`;
  },
  ready() { const f = $("#contact"); if (f) f.onsubmit = async e => { e.preventDefault(); try { D.user = (await api("contact", { name: $("#cn").value, phone: $("#cp").value })).user; toast("Contact saved"); } catch (x) { fail(x); } }; },
  async live() {
    put("speed", D.speeds.map(s => `<button data-speed="${s}" ${pressed(clock.speed === s)}>${s === 1 ? "Real time" : s + "x"}</button>`).join(""));
    put("look", [["bright", "Bright"], ["dark", "Dark"]].map(([v, l]) => `<button data-look="${v}" ${pressed(theme === v)}>${l}</button>`).join(""));
    put("clk", `Bus Buddy time is ${time(now())}. ${clock.traffic} traffic.`);
  },
};
pages.about = {
  title: "Me", full: true,
  html: () => `<div class="row"><button class="round" data-back aria-label="Back">${ic("back")}</button><h1>What this prototype does</h1></div><p style="margin:14px 0 0">Know your bus. Plan your journey. Save your time. Made by Team Transit.</p>
  ${[["Final selection", [["Live Bus Tracking", "Track: buses move on the map, tap one to follow it"], ["Estimated Arrival Time", "Every stop shows a time worked out from where the bus is now"], ["Delay Notifications", "A late bus tells you, with the reason and the new time"]]],
    ["Wow", [["Custom Arrival Alerts", "Pick 2 to 20 minutes ahead on any bus"]]],
    ["Now", [["Route Finder", "Plan: from, to, and the buses to take"], ["Nearby Bus Stops", "Nearby: closest stops with their next buses"], ["Bus Arrival Countdown", "The large minutes on every bus"], ["Smart Stop Reminder", "A full-screen Get off alert before your stop"]]],
    ["How", [["Traffic-Based ETA", "Times stretch at busy hours, from a traffic pattern"], ["Crowd Level Indicator", "An estimate, replaced by what riders report"], ["Alternative Bus Suggestions", "Shown when your bus is late or very full"], ["Smart Journey Planner", "Up to two changes, with when to leave home"]]]]
    .map(([h, r]) => `<h2>${h}</h2><table><tbody>${r.map(([a, b]) => `<tr><td style="width:42%"><b>${a}</b></td><td class="mut">${b}</td></tr>`).join("")}</tbody></table>`).join("")}
  <h2>What is real and what is not</h2><p class="mut">Accounts, alerts, reports, ratings and the planner run on the Bus Buddy server and are saved in its database. The timetable, bus movement, traffic and crowd estimates are made up for the prototype. A driver account can share a phone's real GPS, and riders then see that location. The B1 to B7 names are ours, not official route numbers.</p>`,
};

function authPage(title, sub, fields, button, other) {
  return `<section class="au"><div class="pic"><a href="#track"><img src="icon.svg" alt="">BUS BUDDY</a></div><form novalidate><h1>${title}</h1><p class="mut" style="margin:4px 0 20px">${sub}</p><p class="err" role="alert"></p>${fields}<button class="btn">${button}</button>${other}<p style="text-align:center"><a class="link" style="display:inline-block" href="#track">Continue without an account</a></p></form></section>`;
}
const field = (id, label, type, auto, extra = "") => `<div class="f"><label for="${id}">${label}</label>${type === "password" ? `<div class="pw"><input id="${id}" type="password" autocomplete="${auto}" ${extra}><button type="button" data-show="${id}">Show</button></div>` : `<input id="${id}" type="${type}" autocomplete="${auto}" ${extra}>`}</div>`;
function authForm(path, body) {
  $("form").onsubmit = async e => {
    e.preventDefault();
    const b = $("form .btn"); b.disabled = true; $(".err").textContent = "";
    try { D.user = (await api(path, body())).user; since = -1; go(D.user.role === "driver" ? "#driver" : "#track"); toast("Hi, " + D.user.name.split(" ")[0]); }
    catch (x) { $(".err").textContent = x.message; b.disabled = false; }
  };
}
pages.login = {
  title: "Me", full: true, cls: "auth",
  html: () => authPage("Welcome back", "Log in to your account", field("em", "Email", "email", "email", 'placeholder="you@example.com"') + field("pw", "Password", "password", "current-password") + `<label class="ck" style="margin-bottom:14px"><input type="checkbox" id="rm">Remember me</label>`, "Log in",
    `<p style="text-align:center;margin-top:20px">New here? <a href="#register">Create an account</a></p><div class="card" style="margin-top:20px"><p class="mut sm" style="margin-bottom:10px">For the demo, fill in a ready-made account:</p><div class="row"><button type="button" class="btn alt" data-demo="rider">Rider</button><button type="button" class="btn alt" data-demo="driver">Driver</button></div></div>`),
  ready: () => authForm("login", () => ({ email: $("#em").value, password: $("#pw").value, remember: $("#rm").checked })),
};
pages.register = {
  title: "Me", full: true, cls: "auth",
  html: () => authPage("Create your account", "Keep your alerts and trusted contact", field("nm", "Name", "text", "name", 'maxlength="60"') + field("em", "Email", "email", "email", 'placeholder="you@example.com"') + field("pw", "Password", "password", "new-password") + `<p class="mut sm" style="margin:-10px 0 10px">At least 8 characters</p><label class="ck"><input type="checkbox" id="dr">I drive a bus</label><div id="dc" hidden>${field("code", "Driver code", "text", "off")}</div><label class="ck" style="margin-bottom:14px"><input type="checkbox" id="rm">Remember me</label>`, "Register",
    `<p style="text-align:center;margin-top:20px">Already registered? <a href="#login">Log in</a></p>`),
  ready() { $("#dr").onchange = e => { $("#dc").hidden = !e.target.checked; }; authForm("register", () => ({ name: $("#nm").value, email: $("#em").value, password: $("#pw").value, driver: $("#dr").checked, code: $("#code").value, remember: $("#rm").checked })); },
};

/* ---------- SOS ---------- */
pages.sos = {
  title: "Me", full: true,
  html: () => {
    const u = D.user, c = u && u.contactPhone;
    return `<div class="row"><button class="round" data-back aria-label="Back">${ic("back")}</button><h1>Emergency help</h1></div>
    <button class="sos" id="hold"><span>SOS</span></button><p style="text-align:center">Hold for 2 seconds to call <b>112</b></p><p class="mut sm" style="text-align:center;margin:4px 0 20px">Bus Buddy opens your phone's dialler. It does not contact anyone by itself.</p>
    <div class="pair"><a class="btn alt" href="tel:181">Women's helpline 181</a><a class="btn alt" href="tel:108">Ambulance 108</a></div>
    <h2>${c ? "Message " + esc(u.contactName || "your contact") : "Message someone you trust"}</h2><button class="btn alt" id="share">${ic("pin")}${c ? "Write a text with my location" : "Share my location"}</button>
    <p class="mut sm" style="margin-top:8px">${c ? "Opens a text message for you to send." : "Save a trusted contact in Me to write to them in one tap."}</p>`;
  },
  ready() {
    const b = $("#hold"); let t0 = 0, raf = 0;
    const call = () => { stop(); location.href = "tel:112"; };
    const stop = () => { cancelAnimationFrame(raf); t0 = 0; b.style.setProperty("--p", "0%"); };
    const run = t => { t0 = t0 || t; const p = (t - t0) / 2000; b.style.setProperty("--p", Math.min(100, p * 100) + "%"); if (p >= 1) call(); else raf = requestAnimationFrame(run); };
    b.onpointerdown = e => { e.preventDefault(); stop(); raf = requestAnimationFrame(run); };
    b.onpointerup = b.onpointerleave = b.onpointercancel = stop; b.oncontextmenu = e => e.preventDefault();
    b.onkeydown = e => { if ((e.key === "Enter" || e.key === " ") && !e.repeat) { e.preventDefault(); stop(); raf = requestAnimationFrame(run); } }; b.onkeyup = b.onblur = stop;
    page.stop = stop;
    $("#share").onclick = () => {
      const phone = D.user && D.user.contactPhone;
      const send = async where => {
        const msg = "I need help. " + (where ? "I am here: " + where : "I could not get my location.");
        if (phone) location.href = `sms:${phone}?&body=${encodeURIComponent(msg)}`;
        else if (navigator.share) navigator.share({ text: msg }).catch(() => {});
        else try { await navigator.clipboard.writeText(msg); toast("Message copied", "Paste it to someone you trust."); } catch { toast("Send this message", msg); }
      };
      if (!navigator.geolocation || !isSecureContext) return send("");
      navigator.geolocation.getCurrentPosition(p => send(`https://maps.google.com/?q=${p.coords.latitude.toFixed(5)},${p.coords.longitude.toFixed(5)}`), () => send(""), { timeout: 8000, enableHighAccuracy: true });
    };
  },
};

/* ---------- driver ---------- */
let watch = null, gpsMsg = "", lastFix = 0;
function startGps() {
  stopGps();
  if (!navigator.geolocation || !isSecureContext) { gpsMsg = "This page can't use GPS. Open the https address from the server window."; return; }
  gpsMsg = "Waiting for this phone's location.";
  watch = navigator.geolocation.watchPosition(async p => {
    if (Date.now() - lastFix < 3000) return;
    lastFix = Date.now();
    try { await api("driver/gps", { lat: p.coords.latitude, lon: p.coords.longitude }); gpsMsg = "Sharing this phone's location."; } catch (e) { gpsMsg = e.message; }
  }, e => { gpsMsg = e.code === 1 ? "Location access is blocked. Allow it in the browser settings." : "Waiting for a GPS signal."; }, { enableHighAccuracy: true, maximumAge: 2000, timeout: 20000 });
}
function stopGps() { if (watch !== null) navigator.geolocation.clearWatch(watch); watch = null; gpsMsg = ""; }
pages.driver = {
  title: "Me", full: true,
  html: () => D.user && D.user.role === "driver" ? `<div class="row"><button class="round" data-back aria-label="Back">${ic("back")}</button><h1>Driver mode</h1></div><div id="dv"></div>` : `<h1>Driver mode</h1><p class="empty">Log in with a driver account first.</p><a class="btn" href="#login">Log in</a>`,
  async live() {
    if (!$("#dv")) return;
    const r = await api(`driver?line=${S.dline}&dir=${S.ddir}`);
    if (page.name !== "driver") return;
    if (!r.trip) {
      if (watch !== null) stopGps();
      const l = line(S.dline), ends = [l.stops[l.stops.length - 1], l.stops[0]];
      put("dv", `<h2>Your line</h2><div class="chips">${D.lines.map(x => `<button class="chip" data-dline="${x.code}" ${pressed(x.code === S.dline)}>${x.code}</button>`).join("")}</div>
        <h2>Heading to</h2><div class="seg">${ends.map((e, i) => `<button data-ddir="${i}" ${pressed(S.ddir === i)}>${esc(name(e))}</button>`).join("")}</div>
        <h2>Location</h2><div class="seg"><button data-dmode="sim" ${pressed(S.dmode === "sim")}>Simulated drive</button><button data-dmode="gps" ${pressed(S.dmode === "gps")}>This phone's GPS</button></div><p class="mut sm" style="margin-top:8px">${S.dmode === "sim" ? "The bus follows the demo timetable. You can still report delays." : "Riders see where this phone is. Keep this page open while driving, and only use it when you are on the route."}</p>
        <h2>Pick your trip</h2>${r.trips.map(t => `<button class="arr" data-start="${t.trip}">${badge(S.dline)}<span class="grow"><b class="to num">${time(t.start)} departure</b><span class="mut sm">${t.state === "running" ? "On the road, last stop " + esc(name(t.near)) : "Not left yet"}</span></span><span class="tag ok">Start</span></button>`).join("") || `<p class="empty">No trips in the next 45 minutes.</p>`}`);
      return;
    }
    const t = r.trip;
    if (t.mode === "gps" && watch === null) startGps();
    put("dv", `<div class="card" style="margin-top:14px"><div class="row">${badge(t.line, 1)}<div class="grow"><b style="font-size:19px">to ${esc(name(t.to))}</b><br><span class="mut sm num">${time(t.start)} departure</span></div>${tag(t.delay)}</div><p class="sm" style="margin-top:10px;color:var(--gt)">${t.mode === "gps" ? esc(gpsMsg) : "Riders can see this bus on a simulated drive."}</p></div>
      ${t.held ? `<div class="news" style="margin-top:12px">${ic("warn")}<span><b>Delay reported: ${esc((t.reason || "").toLowerCase())}</b><br>Riders have been told.</span></div><button class="btn" data-clear>Moving again</button>` : `<h2>Report a delay</h2><p class="mut sm" style="margin-bottom:10px">Only while stopped. Riders waiting for this bus are told at once.</p><div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">${[["Heavy traffic", 10], ["Crowded stops", 5], ["Road blocked", 20], ["Breakdown", 30]].map(([w, n]) => `<button class="btn alt" style="min-height:76px;flex-direction:column;gap:2px" data-report="${w}" data-min="${n}">${w}<span class="mut sm">${n} min</span></button>`).join("")}</div>`}
      <h2>Stops ahead</h2><ol class="tl" style="--lc:${tint(t.line)}">${t.stops.map(s => `<li class="${s.passed ? "gone" : ""}"><div class="st"><span class="${s.passed ? "gone" : ""}"><b>${esc(name(s.id))}</b>${!s.passed && (s.waiting || s.off) ? `<em>${[s.waiting ? s.waiting + (s.waiting > 1 ? " riders" : " rider") + " waiting" : "", s.off ? s.off + " getting off" : ""].filter(Boolean).join(", ")}</em>` : ""}</span><span class="num">${time(s.eta)}</span></div></li>`).join("")}</ol>
      <p class="mut sm" style="margin:10px 0 18px">Waiting counts come from riders who turned on alerts for this bus.</p><button class="btn red" data-end>End trip</button>`);
  },
};

/* ---------- clicks ---------- */
document.addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  const d = b.dataset, id = T && T.id;
  if ("back" in d) return history.length > 1 ? history.back() : go("#track");
  if ("line" in d) { S.line = d.line; drawLines(); centre(); return refresh(true); }
  if (d.from) { S.from = +d.from; if (S.to === S.from) S.to = S.from === 1 ? 7 : 1; S.options = null; return go("#plan"); }
  if (d.stop) { return location.replace(tripLink(id, d.stop, T.dest)); }
  if (d.arrive) {
    const n = +d.arrive, on = T.alerts.find(a => a.kind === "arrive" && a.stop === T.stop && a.minutes === n);
    if (on) return act("alert/cancel", { id: on.id });
    askPermission();
    return act("alert", { trip: id, stop: T.stop, kind: "arrive", minutes: n }, () => toast(`Alert set for ${n} min away`, "You will also hear about delays."));
  }
  if ("follow" in d) { if (!T.following) askPermission(); return act("follow", { trip: id, stop: T.stop, on: !T.following }); }
  if (d.off) {
    askPermission();
    const s = T.stops.find(x => x.id === +d.off), m = (s.eta - now()) / 60 > 3 ? 3 : 1;
    return act("alert", { trip: id, stop: s.id, kind: "getoff", minutes: m }, () => location.replace(tripLink(id, T.stop, s.id)));
  }
  if (d.cancel) return act("alert/cancel", { id: +d.cancel });
  if (d.crowd) return act("crowd", { trip: id, level: +d.crowd }, () => toast("Thanks", "Other riders can see this now."));
  if (d.star) return act("rate", { trip: id, stars: +d.star });
  if ("comment" in d) { const c = $("#rc").value; b.focus(); return act("rate", { trip: id, stars: T.myRating, comment: c }, () => { toast("Thanks for the feedback"); $("#t-rate").last = ""; }); }
  if (d.open) { S.open = S.open === +d.open ? -1 : +d.open; return drawOptions(); }
  if (d.journey) {
    askPermission();
    return act("journey", { legs: S.options[+d.journey].legs }, () => toast("Alerts are set for this journey", "See them in Alerts."));
  }
  if ("perm" in d) return Notification.requestPermission().then(() => refresh(true));
  if (d.look) { setTheme(d.look); marks.forEach(m => m.remove()); marks.clear(); drawLines(); return refresh(true); }
  if (d.speed) return act("speed", { speed: +d.speed }, r => setClock(r.clock));
  if ("logout" in d) return api("logout", {}).then(() => { D.user = null; since = -1; live.unread = 0; stopGps(); show(); nav(); }).catch(fail);
  if (d.show) { const i = $("#" + d.show), on = i.type === "password"; i.type = on ? "text" : "password"; b.textContent = on ? "Hide" : "Show"; return; }
  if (d.demo) { $("#em").value = d.demo + "@demo.bus"; $("#pw").value = "busbuddy123"; return $("form").requestSubmit(); }
  if (d.dline) { S.dline = d.dline; return refresh(true); }
  if (d.ddir) { S.ddir = +d.ddir; return refresh(true); }
  if (d.dmode) { S.dmode = d.dmode; return refresh(true); }
  if (d.start) return act("driver/start", { trip: d.start, mode: S.dmode });
  if (d.report) return act("driver/report", { reason: d.report, minutes: +d.min }, r => toast("Delay reported", r.told ? `${r.told} ${r.told > 1 ? "riders" : "rider"} told.` : "Shown to riders on the map and board."));
  if ("clear" in d) return act("driver/clear", {});
  if ("end" in d) return act("driver/end", {}, stopGps);
});

/* ---------- running the app ---------- */
const go = h => { if (location.hash === h) show(); else location.hash = h; };
const tabs = [["track", "bus", "Track"], ["nearby", "pin", "Nearby"], ["plan", "route", "Plan"], ["alerts", "bell", "Alerts"], ["me", "user", "Me"]];
function nav() {
  const t = page.name === "trip" ? "Track" : pages[page.name].title;
  const h = tabs.map(([n, i, l]) => `<a href="#${n}" ${t === l ? 'aria-current="page"' : ""}>${ic(i)}${l}${n === "alerts" && live.unread ? `<i aria-label="${live.unread} new">${live.unread}</i>` : ""}</a>`).join("");
  const el = $("#nav"); if (el.last !== h) el.innerHTML = el.last = h;
}
function show() {
  const [n, ...args] = location.hash.slice(1).split("/"), nm = Object.hasOwn(pages, n) && (n !== "trip" || args[0]) ? n : "track";
  if (page.stop) page.stop();
  viewFailed = false; statusBanner();
  const sameTrip = nm === "trip" && page.name === "trip" && page.args[0] === args[0];
  page = { name: nm, args, stop: null };
  if (sameTrip) return refresh(true);
  const p = pages[nm];
  T = null;
  document.body.className = (p.full ? "full " : "") + (p.cls || "");
  if (focus) { focus = null; }
  follow = false;
  $("#view").innerHTML = p.html();
  $("#sheet").scrollTop = 0;
  if (p.ready) p.ready();
  drawLines(); nav(); centre();
  document.title = (nm === "track" ? "" : ({ trip: "Bus", login: "Log in", register: "Register", sos: "Emergency help", driver: "Driver mode" }[nm] || p.title) + " Â· ") + "Bus Buddy";
  refresh(true);
}
const warning = document.createElement("div");
warning.id = "updates-warning";
warning.setAttribute("role", "status");
warning.hidden = true;
document.body.append(warning);
let viewFailed = false, polling = false, revision = 0;
function statusBanner() {
  warning.hidden = online && !viewFailed;
  warning.textContent = online ? "This view could not update. Retrying…" : "Updates paused. Positions and times may be outdated. Reconnecting…";
}
async function refresh(force) {
  const p = pages[page.name];
  if (!p.live || (!force && p.every && Date.now() - drawn < p.every * 1000)) return;
  drawn = Date.now();
  const request = ++revision, current = page;
  try {
    await p.live();
    if (request === revision && current === page) { viewFailed = false; statusBanner(); }
  }
  catch (e) {
    if (request !== revision || current !== page) return;
    viewFailed = true; statusBanner(); drawn = 0;
    if (force) fail(e);
  }
}
async function loop() {
  if (polling || !D || !D.stops) return;
  polling = true;
  try {
    const r = await api("live?since=" + since);
    if (!online) { online = true; toast("Connected again"); }
    setClock(r.clock);
    const first = since < 0;
    live = r; since = r.last;
    if (!first) r.notes.forEach(announce);
    if (r.roadsVersion !== D.roadsVersion) { const u = D.user; D = await api("init"); D.user = D.user || u; drawLines(); }
    drawBuses(); nav(); await refresh();
  } catch (e) { if (online) { online = false; fail(e); } }
  polling = false; statusBanner();
  clearTimeout(timer); timer = setTimeout(loop, document.hidden ? 4000 : 2000);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) { clearTimeout(timer); loop(); } });
addEventListener("hashchange", show);
(async () => {
  try { D = await api("init"); } catch (e) { $("#view").innerHTML = `<h1>Can't start</h1><p class="empty">${esc(e.message)}</p><button id="retry-start" class="btn">Retry</button>`; $("#retry-start").onclick = () => location.reload(); return; }
  if (!D.stops[S.stop]) S.stop = 1; if (!D.stops[S.from]) S.from = 1; if (!D.stops[S.to]) S.to = 7;
  setClock(D.clock); show(); requestAnimationFrame(animate); loop();
})();
