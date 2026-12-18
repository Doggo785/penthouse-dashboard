// Homelab Dashboard: reads data/status.json (every 30 s) and data/history.json (every 60 s).
// Read-only: nothing here can act on the server. Every value from the data is escaped.
"use strict";

const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const COLOR = {ok: "--ok", up: "--ok", degraded: "--degraded", pending: "--degraded", down: "--down",
  maintenance: "--maintenance", unknown: "--unknown", stale: "--unknown"};
const led = (s, cls = "") => `<i class="led ${cls}" style="--c:var(${COLOR[s] || "--unknown"})" aria-hidden="true"></i>`;
const href = u => /^https?:\/\//.test(u || "") ? u : null;
const link = (u, text, cls = "") => href(u) ? `<a class="${cls}" href="${esc(u)}" target="_blank" rel="noopener">${text}</a>` : text;
const n0 = x => x == null ? "—" : Math.round(x).toLocaleString("en-US");
const pct = x => x == null ? "—" : `${Math.round(x)} %`;
const bytes = n => n == null ? "—" : n >= 1e12 ? `${(n / 1e12).toFixed(1)} TB` : n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.round(n / 1e6)} MB`;
const gib = n => n == null ? "—" : `${(n / 2 ** 30).toFixed(1)}`;
const bits = n => n == null ? "—" : n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : `${Math.round(n / 1e3)}k`;
const rate = n => n == null ? "—" : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB/s` : `${Math.round(n / 1e3)} kB/s`;
const tokens = n => n >= 1e6 ? `${(n / 1e6).toFixed(2)} M` : n >= 1e3 ? `${Math.round(n / 1e3)} k` : String(n);
const T = iso => iso ? new Date(iso) : null;
const hm = iso => iso ? T(iso).toLocaleTimeString("en-GB", {hour: "2-digit", minute: "2-digit"}) : "—";
const dmy = iso => iso ? T(iso).toLocaleDateString("en-GB", {day: "numeric", month: "short"}) : "—";
const wday = iso => iso ? T(iso).toLocaleDateString("en-GB", {weekday: "short", day: "numeric"}) : "—";
function dur(sec) {
  if (sec == null) return "—";
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
  return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`;
}
const age = iso => iso ? (Date.now() - T(iso)) / 1000 : null;
function ago(iso) {
  const s = age(iso);
  if (s == null) return "never";
  if (s < 90) return "just now";
  return s < 86400 * 2 ? `${dur(s)} ago` : `${Math.floor(s / 86400)} days ago`;
}
const stamp = iso => {
  if (!iso) return "never";
  const t = T(iso), s = Math.max(0, Math.round(age(iso)));
  const clock = t.toLocaleTimeString("en-GB", {hour: "2-digit", minute: "2-digit", second: "2-digit"});
  const day = t.toDateString() === new Date().toDateString() ? "" : t.toLocaleDateString("en-GB", {day: "2-digit", month: "short"}) + " ";
  return `${day}${clock} · ${s < 120 ? s + " s" : dur(s)} ago`;
};
const sameDay = iso => T(iso).toDateString() === new Date().toDateString();
const when = iso => !iso ? "—" : sameDay(iso) ? hm(iso) : `${wday(iso)} ${hm(iso)}`;
// On a phone each block folds to one summary line (LED + key figure); see SUMMARY and the CSS.
function put(id, html) {
  const sec = $(id), f = SUMMARY[id];
  if (!f) { sec.innerHTML = html; return; }
  let st, text;
  try { [st, text] = f(); } catch { [st, text] = ["unknown", "—"]; }
  const open = isOpen(id, st);
  sec.classList.toggle("open", open);
  sec.innerHTML = `<button class="fold" type="button" aria-expanded="${open}" aria-controls="${id}-body" data-status="${st}">
    ${led(st, st === "down" ? "blink" : "")}<span class="t">${id}</span><span class="sum">${esc(text)}</span></button><div class="body" id="${id}-body">${html}</div>`;
}
const bh = (title, right = "") => `<div class="bh"><span class="t">${title}</span><span class="m">${right}</span></div>`;

let S = null, H = null;

// ------------------------------------------------------------------ overview
const SEGS = 16;
function vu(fill, hotAt) {
  let s = "";
  for (let i = 0; i < SEGS; i++) {
    const p = (i + .5) / SEGS * 100;
    s += `<i class="${p <= fill ? (p >= hotAt ? "hot" : "on") : ""}"></i>`;
  }
  return `<span class="vu" aria-hidden="true">${s}</span>`;
}

function overview() {
  const o = S.overall, crit = S.services.filter(s => s.tier === "critical");
  const stale = age(S.generated_at) > 60;
  let first;
  if (o.status === "ok" && !stale) {
    const li = o.last;
    const last = li ? `Last incident ${ago(li.end || li.start)} · ${esc(li.service)}, ${dur(((T(li.end) || new Date()) - T(li.start)) / 1000)} on ${dmy(li.start)}`
      : "No incident recorded";
    const b = (S.hermes || {}).brief;
    const brief = !b ? "" : b.sent ? `Morning brief sent ${hm(b.at)} ✓` : b.missed ? "Morning brief not sent ✗" : "Morning brief due this morning";
    first = `<div class="status"><h1>${led("ok")}${esc(o.word)}</h1><div class="m2">${last}</div><div class="m2">${brief}</div></div>`;
  } else {
    const rows = o.problems.slice();
    if (stale) rows.unshift({level: "unknown", title: "Dashboard data", since: S.generated_at, cause: `${dur(age(S.generated_at))} old · collector stopped?`});
    const shown = rows.slice(0, 4), more = rows.length - shown.length;
    const head = stale && o.status === "ok" ? "Stale data" : `${o.word} · ${rows.length} problem${rows.length > 1 ? "s" : ""}`;
    first = `<div class="status problems"><h1>${led(stale && o.status === "ok" ? "unknown" : o.status, o.status === "down" ? "blink" : "")}${esc(head)}</h1>
      ${shown.map(p => `<div class="row">${led(p.level)}<span class="val">${esc(p.title)}</span><span class="m2">since ${when(p.since)}</span>
        <span class="grow1" title="${esc(p.cause)}">— ${esc(p.cause)}</span>${href(p.link) ? link(p.link, "open ↗", "m2") : ""}</div>`).join("")}
      ${more > 0 ? `<div class="m">+${more} more below</div>` : ""}</div>`;
  }
  const strip = `<div class="strip" aria-label="Critical Services">${crit.map(s => `<span class="ch" title="${esc(s.name)}: ${esc(s.status)}${s.cause ? " — " + esc(s.cause) : ""}">${led(s.status, s.status === "down" ? "blink" : "")}<span>${esc(s.name)}</span></span>`).join("")}</div>`;
  const k = S.keys, disk = S.server.disks.find(d => d.mount === k.free_disk_mount);
  const meters = [
    ["CPU", pct(k.cpu), k.cpu ?? 0, 85],
    ["Max temp", k.max_temp == null ? "—" : `${Math.round(k.max_temp)} °C`, (k.max_temp ?? 0), 85],
    ["Media free", bytes(k.media_free), k.media_percent ?? 0, 85],
    ["Watching", `${k.watching} now`, Math.min(100, k.watching * 20), 101],
  ].map(([label, v, fill, hot]) => `<div class="meter" title="${label === "Media free" ? "Space left for films and series (3-disk pool, reserves excluded)" : ""}"><span class="m">${label}</span>${vu(fill, hot)}<span class="val">${v}</span></div>`).join("");
  const counter = `<div class="counter" title="Incident = unplanned Down of a Critical Service for 5 min or more"><b>${o.days}</b><span>days without incident<br>record ${o.record}</span></div>`;
  put("overview", first + strip + `<div class="meters">${meters}</div>` + counter);
  document.title = `DogPenthouse · ${o.status === "ok" ? "OK" : o.word}`;
  const c = getComputedStyle(document.documentElement).getPropertyValue(COLOR[o.status] || "--unknown").trim();
  $("favicon").href = `data:image/svg+xml,${encodeURIComponent(`<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><circle cx='8' cy='8' r='5' fill='${c}'/></svg>`)}`;
}

// ------------------------------------------------------------------ media
const REQ = {"Stuck": "--degraded", "Downloading": "--ink", "Searching": "--ink-2", "Not Released": "--ink-3"};
function reqDetail(r) {
  if (r.state === "Stuck") return `${esc(r.detail)} · since ${dmy(r.since)}`;
  if (r.state === "Downloading") return `${r.percent ?? "?"} %${r.left ? ` · ${dur(r.left)} left` : ""}`;
  if (r.state === "Searching") return r.date ? `released ${dmy(r.date)}` : esc(r.detail || "");
  return r.date ? `out ${dmy(r.date)}${(r.detail || "").includes("estimated") ? " (est.)" : ""}` : esc(r.detail || "no date");
}
function poolRow() {
  const p = S.server.media_pool;
  if (!p) return "";
  const parts = p.branches.map(b => `${esc(b.name)} ${b.usable == null ? "missing" : bytes(b.usable)}`).join(" · ");
  return `<div class="row" title="Films and series live on a pool of 3 disks; each disk keeps a reserve the pool never fills">
      <span class="m2" style="width:64px;flex:none">Storage</span>
      <div class="bar" style="flex:1;align-self:center"><i class="${p.percent > 85 ? "hot" : ""}" style="width:${p.percent || 0}%"></i></div>
      <span style="width:44px;text-align:right">${pct(p.percent)}</span></div>
    <div class="row m small"><span class="grow1">${bytes(p.usable)} free · ${parts}</span></div>
    <div class="hr"></div>`;
}
function media() {
  const m = S.media, reqs = m.requests || [], stuck = reqs.filter(r => r.state === "Stuck").length;
  const base = S.links.requests;
  const rows = reqs.slice(0, 6).map(r => `<div class="row req">
      <span class="badge" style="--c:var(${REQ[r.state]})">${r.state}</span>
      <span class="grow1">${link(r.link, `<span class="val">${esc(r.title)}</span>`)} <span class="m">${reqDetail(r)}</span></span>
      <span class="m right">${esc(r.who)}</span></div>`).join("");
  const more = reqs.length > 6 ? `<div>${link(base + "/requests", `+${reqs.length - 6} more in Jellyseerr ↗`, "m")}</div>` : "";
  const playing = (m.playing || []).map(p => `<div><div class="row"><span class="val">${esc(p.who)}</span><span class="grow1">${esc(p.what)}</span>
      ${p.transcoding ? `<span class="badge" style="--c:var(--degraded)" title="${esc((p.reasons || []).join(", "))}">▲ Transcoding ${esc(p.transcoding)}</span>` : `<span class="m">${p.paused ? "paused" : "direct"}</span>`}</div>
      <div class="row m small"><span>${esc(p.device)}</span><span class="right">${p.percent ?? "?"} %</span></div><div class="bar"><i style="width:${p.percent || 0}%"></i></div></div>`).join("");
  const q = m.qbittorrent || {}, v = S.security.vpn;
  put("media", `${bh("Media", `${reqs.length} request${reqs.length === 1 ? "" : "s"}${stuck ? ` · <span class="badge" style="--c:var(--degraded)">${stuck} stuck</span>` : ""}`)}
    <div class="list">${rows || `<div class="empty">Nothing awaited on Dogflix.</div>`}${more}</div>
    <div class="hr"></div>
    <div class="bh"><span class="m2">Now playing</span><span class="m">${(m.playing || []).length} stream${(m.playing || []).length === 1 ? "" : "s"}</span></div>
    <div class="list">${playing || `<div class="empty">Nobody is watching.</div>`}</div>
    <div class="hr"></div>
    <div class="split">
      <div><div class="m2" style="margin-bottom:6px">Next 7 days</div><div class="list">${(m.upcoming || []).slice(0, 5).map(u => `<div class="row"><span class="m" style="width:52px;flex:none">${wday(u.date)}</span><span class="grow1">${esc(u.title)}</span></div>`).join("") || `<div class="empty">Nothing planned.</div>`}</div></div>
      <div><div class="m2" style="margin-bottom:6px">Recently added</div><div class="list">${(m.recent || []).map(r => `<div class="row"><span class="grow1" title="${dmy(r.at)}">${esc(r.title)}</span></div>`).join("")}</div></div>
    </div>
    <div class="hr"></div>
    ${poolRow()}
    <div class="row">${link(S.links.qbittorrent, "qBittorrent", "m2")}<span class="grow1">↓ ${rate(q.down)} · ↑ ${rate(q.up)} · ${q.active ?? 0} active</span>
      <span class="m right">${led(v && v.ip ? "ok" : "down")} ${v && v.ip ? `VPN ${esc(v.country)}` : "VPN down"}</span></div>`);
}

// ------------------------------------------------------------------ charts
function chart(title, series, o = {}) {
  const W = 300, Hh = 70, t0 = o.t0 ?? Date.now() / 1000 - 86400, t1 = o.t1 ?? Date.now() / 1000;
  const vals = series.flatMap(s => s.pts.map(p => p[1]));
  const lo = o.lo ?? 0, hi = Math.max(o.hi ?? 0, vals.length ? Math.ceil(Math.max(...vals) / (o.step || 10)) * (o.step || 10) : 1, lo + 1);
  const x = t => (t - t0) / (t1 - t0) * W, y = v => Hh - (v - lo) / (hi - lo) * Hh;
  const grid = [lo, (lo + hi) / 2, hi].map(v => `<line x1="0" x2="${W}" y1="${y(v)}" y2="${y(v)}"/><text class="axis" x="${W + 4}" y="${y(v) + 3}">${+v.toFixed(1)}</text>`).join("");
  const lines = series.filter(s => s.pts.length).map(s => `<polyline fill="none" stroke="var(${s.c})" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"
      ${s.dash ? 'stroke-dasharray="4 4"' : ""} data-name="${esc(s.name)}" points="${s.pts.map(p => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ")}"/>`).join("");
  const key = series.filter(s => !s.dash).length > 1
    ? `<span class="key m">${series.filter(s => !s.dash).map(s => `<span><i style="background:var(${s.c})"></i>${esc(s.name)}</span>`).join("")}</span>`
    : `<span class="m">${o.note || ""}</span>`;
  const data = esc(JSON.stringify({t0, t1, unit: o.unit || "", s: series.map(s => ({n: s.name, c: s.c, p: s.pts}))}));
  return `<div class="chart"><div class="ct"><span class="m2">${esc(title)}</span>${key}</div>
    <svg viewBox="0 0 ${W} ${Hh}" preserveAspectRatio="none" role="img" aria-label="${esc(title)}" data-chart="${data}"><g class="grid">${grid}</g>${lines}
    <line class="xh" x1="0" x2="0" y1="0" y2="${Hh}" stroke="currentColor" stroke-opacity=".35" visibility="hidden"/></svg>
    <div class="ax"><span>${o.from || "−24 h"}</span><span>${o.mid || "−12 h"}</span><span>${o.to || "now"}</span></div>
    ${vals.length ? "" : `<div class="m small">collecting data…</div>`}</div>`;
}

function wireCharts() {
  const tip = $("tip");
  document.querySelectorAll("svg[data-chart]").forEach(svg => {
    const d = JSON.parse(svg.dataset.chart), xh = svg.querySelector(".xh");
    svg.onpointermove = e => {
      const r = svg.getBoundingClientRect(), f = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
      const t = d.t0 + f * (d.t1 - d.t0);
      xh.setAttribute("x1", f * 300); xh.setAttribute("x2", f * 300); xh.setAttribute("visibility", "visible");
      const rows = d.s.map(s => {
        if (!s.p.length) return "";
        const near = s.p.reduce((a, b) => Math.abs(b[0] - t) < Math.abs(a[0] - t) ? b : a);
        return Math.abs(near[0] - t) < (d.t1 - d.t0) / 40 ? `<span style="color:var(${s.c})">■</span> ${esc(s.n)} ${+near[1].toFixed(1)} ${esc(d.unit)}` : "";
      }).filter(Boolean);
      tip.innerHTML = `<span class="m">${new Date(t * 1000).toLocaleString("en-GB", {weekday: "short", hour: "2-digit", minute: "2-digit"})}</span><br>${rows.join("<br>") || "no data"}`;
      // a finger hides what is under it: on touch the tip goes above the finger
      const touch = e.pointerType === "touch";
      tip.style.left = `${Math.max(4, Math.min(e.clientX + (touch ? -tip.offsetWidth / 2 : 12), innerWidth - tip.offsetWidth - 4))}px`;
      tip.style.top = `${Math.max(4, touch ? e.clientY - tip.offsetHeight - 28 : e.clientY - 10)}px`;
      tip.style.opacity = 1;
    };
    svg.onpointerdown = svg.onpointermove;
    svg.onpointerleave = e => { if (e.pointerType !== "touch") hideTip(); };
  });
}
function hideTip() {
  $("tip").style.opacity = 0;
  document.querySelectorAll("svg .xh").forEach(x => x.setAttribute("visibility", "hidden"));
}
addEventListener("scroll", hideTip, {passive: true});
document.addEventListener("pointerdown", e => { if (!e.target.closest("svg[data-chart]")) hideTip(); });

// ------------------------------------------------------------------ server
// Containers with a random Docker name (started by a tool without --name) carry a label from their image.
const cname = c => { const n = c.label || c.name; return n.length > 28 ? n.slice(0, 27) + "…" : n; };
const ctrLabel = n => ((S.services || []).flatMap(s => s.containers).concat(S.other_containers || []).find(c => c.name === n) || {}).label || n;

function server() {
  const v = S.server, cpu = v.cpu || {}, mem = v.memory || {}, g = v.gpu || {}, net = v.network || {};
  const running = S.services.flatMap(s => s.containers).concat(S.other_containers || []);
  const restarting = running.filter(c => c.state === "restarting").length;
  const tiles = [
    ["CPU", pct(cpu.percent), `load ${(cpu.load || []).join(" ")}`],
    ["RAM", pct(mem.percent), `${gib(mem.used)}/${gib(mem.total)} GiB · swap ${gib(mem.swap_used)}`],
    ["CPU temp", v.cpu_temp == null ? "—" : `${Math.round(v.cpu_temp)} °C`, "k10temp"],
    ["GPU", g.temp == null ? "—" : `${Math.round(g.temp)} °C`, `${pct(g.percent)} · VRAM ${gib(g.vram_used)}/${gib(g.vram_total)}`],
    ["Encode", `${g.encode_sessions ?? 0} session${g.encode_sessions === 1 ? "" : "s"}`, "Jellyfin · Immich"],
    ["Network", `↓${bits(net.in)} ↑${bits(net.out)}`, `bit/s · VPN ↓${bits(net.vpn_in)}`],
    ["Uptime", dur(v.uptime), `since ${dmy(v.boot)}`],
    ["Containers", `${running.filter(c => c.state === "running").length}`, `running · ${restarting} restarting`],
  ].map(([k, val, s]) => `<div class="tile"><span>${k}</span><b>${val}</b><span title="${esc(s)}">${esc(s)}</span></div>`).join("");
  const disks = v.disks.map(d => {
    const fresh = d.smart_at && age(d.smart_at) < 7200;
    const smart = d.bad_sectors ? `<span class="badge" style="--c:var(--down)">Disk failing</span>`
      : fresh ? `<span class="badge" style="--c:var(--ok)">SMART ✓</span>` : `<span class="badge" style="--c:var(--ink-3)" title="smartd skips sleeping disks">standby</span>`;
    return `<div class="row disk"><span style="width:64px;flex:none">${esc(d.name)}</span><span class="m mnt" style="width:96px;flex:none">${esc(d.mount)}</span>
      <div class="bar" style="flex:1;align-self:center"><i class="${d.percent > 85 ? "hot" : ""}" style="width:${d.percent || 0}%"></i></div>
      <span style="width:44px;text-align:right">${pct(d.percent)}</span><span class="m" style="width:52px;text-align:right">${d.temp == null ? "—" : `${d.temp} °C`}</span>
      <span style="width:86px;text-align:right">${smart}</span></div>`;
  }).join("");

  let charts = `<div class="m small">loading history…</div>`, rt = "";
  if (H) {
    const now = Date.now() / 1000, mount = S.keys.free_disk_mount, fill = (H.fill || {})[mount] || [], fc = (H.forecast || {})[mount];
    const fpts = fill.slice();
    let note = fill.length < 3 ? "collecting data…" : "not filling up";
    const extra = [];
    if (fc && fc.days_to_full != null && fill.length) {
      const last = fill[fill.length - 1];
      extra.push({name: "Forecast", c: "--s1", dash: 1, pts: [last, [now + 14 * 86400, last[1] + fc.per_day * ((now + 14 * 86400 - last[0]) / 86400)]]});
      note = `full in ~${fc.days_to_full > 60 ? `${Math.round(fc.days_to_full / 30)} months` : `${fc.days_to_full} days`}`;
    }
    const vals = fpts.map(p => p[1]);
    const lo = vals.length ? Math.max(0, Math.floor(Math.min(...vals) / 10) * 10) : 0;
    charts = `<div class="charts sub">
      ${chart("CPU · RAM %", [{name: "CPU", c: "--s1", pts: H.cpu}, {name: "RAM", c: "--s2", pts: H.ram}], {hi: 100, unit: "%"})}
      ${chart("Temps °C", [{name: "CPU", c: "--s1", pts: H.t_cpu}, {name: "GPU", c: "--s2", pts: H.t_gpu}, {name: "Disk", c: "--s3", pts: H.t_disk}], {lo: 20, hi: 60, unit: "°C"})}
      ${chart(`${mount} %`, [{name: "Fill", c: "--s1", pts: fpts}, ...extra], {t0: now - 30 * 86400, t1: now + 14 * 86400, lo, hi: lo + 20, unit: "%", note, from: "−30 d", mid: "", to: "+14 d"})}
      ${chart("Network Mb/s", [{name: "In", c: "--s1", pts: H.net_in.map(p => [p[0], p[1] / 1e6])}, {name: "Out", c: "--s2", pts: H.net_out.map(p => [p[0], p[1] / 1e6])}, {name: "VPN", c: "--s3", pts: H.vpn_in.map(p => [p[0], p[1] / 1e6])}], {hi: 1, step: 1, unit: "Mb/s"})}
    </div>`;
    rt = Object.entries(H.response || {}).map(([svc, pts]) => {
      const vs = pts.map(p => p[1]), mx = Math.max(...vs, 1), mn = Math.min(...vs, 0), t0 = now - 86400;
      const line = vs.length > 1 ? `<polyline fill="none" stroke="var(--ink-3)" stroke-width="1.5" points="${pts.map(p => `${((p[0] - t0) / 864).toFixed(1)},${(15 - (p[1] - mn) / (mx - mn || 1) * 13).toFixed(1)}`).join(" ")}"/>` : "";
      return `<div class="row"><span style="width:96px;flex:none" class="grow1">${esc(svc)}</span><svg viewBox="0 0 100 16" preserveAspectRatio="none" aria-hidden="true">${line}</svg>
        <span class="val" style="width:60px;text-align:right">${vs.length ? `${n0(vs[vs.length - 1])} ms` : "—"}</span></div>`;
    }).join("");
  }
  put("server", `${bh("Server", `${esc(g.name || "")} · up ${dur(v.uptime)}`)}
    <div class="tiles">${tiles}</div>
    <div class="list sub">${disks}</div>
    ${charts}
    <div class="hr"></div>
    <div class="m2" style="margin-bottom:6px">Response time, last 24 h</div>
    <div class="rt">${rt}</div>`);
}

// ------------------------------------------------------------------ side blocks
function backups() {
  const b = S.backups;
  if (!b) return put("backups", `${bh("Backups")}<div class="empty">No backup data.</div>`);
  const line = (label, x, detail, where) => {
    const okNow = x.last_success && age(x.last_success) < 48 * 3600;
    return `<div><div class="row">${led(okNow ? "ok" : "degraded")}<span class="val" style="width:64px">${label}</span>
      <span class="grow1">${x.last_success ? `${when(x.last_success)} ${okNow ? "✓" : `· ${ago(x.last_success)} ✗`}` : "no success in 21 days ✗"}</span><span class="m right">${where}</span></div>
      <div class="m small indent" title="${esc(x.last_error || "")}">${okNow ? detail : esc(x.last_error || detail)}</div></div>`;
  };
  put("backups", `${bh("Backups", link(S.links.backup_heartbeat, "heartbeat ↗"))}<div class="list">
    ${line("Local", b.local, `${dur(b.local.duration)} · ${esc(b.local.size || "?")}`, "/srv/archive")}
    ${line("Offsite", b.offsite, `${b.offsite.nights ?? "?"} nights kept · restic check ${b.offsite.check_ok ? "OK" : "not run"}`, "Backblaze B2")}</div>`);
}

function updates() {
  const u = S.updates, sec = S.overall.problems.filter(p => p.title === "Security");
  if (!u) return put("updates", `${bh("Updates")}<div class="empty">No output from server-watch yet.</div>`);
  const items = u.items || [];
  const badge = sec.length ? `<span class="badge" style="--c:var(--degraded)">⚠ Security</span>` : "no security fix";
  put("updates", `${bh("Updates", `${items.length} available · ${badge}`)}<div class="list">
    ${items.slice(0, 5).map(i => `<div class="row"><span class="m">${i.security ? "!" : "·"}</span><span class="grow1">${esc(ctrLabel(i.what))} <span class="m">${esc(i.cur)} → ${esc(i.new)}</span></span></div>`).join("") || `<div class="empty">Everything is up to date.</div>`}
    ${items.length > 5 ? `<div class="m">+${items.length - 5} more</div>` : ""}</div>
    <div class="m small sub">checked ${when(u.checked_at)}${(u.errors || []).length ? ` · ${u.errors.length} check(s) failed` : ""}</div>`);
}

function hermes() {
  const h = S.hermes;
  if (!h) return put("hermes", `${bh("Hermes")}<div class="empty">No Hermes data.</div>`);
  const b = h.brief || {}, tk = h.tokens;
  const brief = b.sent ? `sent ${hm(b.at)} ✓` : b.missed ? `<span class="badge" style="--c:var(--degraded)">not sent ✗</span>` : "due this morning";
  put("hermes", `${bh("Hermes", `${led(h.gateway.active ? "ok" : "down")} gateway ${h.gateway.active ? `up ${dur(age(h.gateway.since))}` : "stopped"}`)}
    <div class="row"><span class="m2" style="width:104px;flex:none">Morning brief</span><span class="val">${brief}</span></div>
    <div class="row"><span class="m2" style="width:104px;flex:none">Tokens</span><span class="grow1">${tokens(tk.today.tokens)} today <span class="m">$${tk.today.cost_usd}</span> · ${tokens(tk.week.tokens)} week <span class="m">$${tk.week.cost_usd}</span></span></div>
    <div class="list sub">${h.tasks.slice(0, 6).map(t => `<div class="row" title="${esc(t.error)}">${led(t.failed ? "degraded" : "ok")}<span class="grow1">${esc(t.name)}</span><span class="m right">next ${when(t.next)}</span></div>`).join("")}</div>`);
}

function game() {
  const health = (S.game_health || []).map(x => `${led(x.status)} ${esc(x.name)}`).join(" · ");
  const srv = (S.game || []).map(g => {
    const st = g.state === "Running" ? led("ok") : g.state === "Crashed" ? led("down", "blink") : led("ok", "off");
    const p = g.players;
    return `<div><div class="row">${st}<span class="val">${esc(g.name)}</span><span class="${g.state === "Crashed" ? "badge" : "m"}" style="--c:var(--down)">${g.state}</span>
      <span class="m right">${g.state === "Running" ? `${g.cpu == null ? "—" : Math.round(g.cpu) + " %"} · ${bytes(g.mem)}` : ""}</span></div>
      <div class="m small indent">${g.state === "Running" ? `${p ? (p.online ? `${p.online} online: ${esc(p.names.join(", "))}` : "nobody online") : "starting…"} · ` : ""}${esc(g.address || "")}</div></div>`;
  }).join("");
  put("game", `${bh("Game", health)}<div class="list">${srv || `<div class="empty">No game server.</div>`}</div>`);
}

// CrowdSec (S8): engine + firewall bouncer, test week, bans, alerts kept 7 days, community blocklist.
function crowdsecRow(cs) {
  if (!cs) return `<div class="row">${led("ok", "off")}<span class="m">CrowdSec not installed</span></div>`;
  const n = x => (x || 0).toLocaleString("en-US");
  if (!cs.running) return `<div class="row">${led("down")}<span class="grow1">CrowdSec stopped · nothing detected, community list not applied</span></div>`;
  const bans = cs.simulation ? `${n(cs.local)} would-be ban${cs.local === 1 ? "" : "s"} (test week, nothing blocked)` : `${n(cs.local)} IP${cs.local === 1 ? "" : "s"} banned`;
  const tip = [`Firewall bouncer: ${cs.firewall ? "running" : "STOPPED"}`,
    cs.capi_pull ? `Community list refreshed ${stamp(cs.capi_pull)}` : "Community list: no pull since the engine restarted (kept from the database)",
    cs.top.length ? `Top alerts (7 d): ${cs.top.join(", ")}` : "No local alert in the last 7 days",
    `Bouncers: ${Object.keys(cs.bouncers).join(", ") || "none polling"}${(cs.stale || []).length ? ` · NOT SYNCING: ${cs.stale.join(", ")}` : ""}`].join("\n");
  return `<div class="row" title="${esc(tip)}">${led(cs.firewall && !(cs.stale || []).length ? "ok" : "degraded")}<span class="grow1">CrowdSec · ${bans} · ${plural(cs.alerts, "alert")} (7 d) · ${n(cs.community)} community IPs blocked</span></div>`;
}

function security() {
  const s = S.security, sec = S.overall.problems.filter(p => p.title === "Security");
  const fw = s.firewall || {};
  const certs = (s.certificates || []).map(c => `<span style="white-space:nowrap">${esc(c.domain.split(".")[0])} <span class="${c.days != null && c.days < 14 ? "badge" : "m"}" style="--c:var(--degraded)">${c.days == null ? "?" : c.days + " d"}</span></span>`).join("");
  put("security", `${bh("Security", sec.length ? `<span class="badge" style="--c:var(--degraded)">⚠ ${sec.length} security issue${sec.length > 1 ? "s" : ""}</span>` : "no KEV hit")}
    <div class="list">
      ${sec.map(p => `<div class="row">${led("degraded")}<span class="grow1">${link(p.link, esc(p.cause))}</span></div>`).join("")}
      <div class="row">${led(s.vpn && s.vpn.ip ? "ok" : "down")}<span class="grow1">VPN ${s.vpn ? `${esc(s.vpn.ip)} · ${esc(s.vpn.country)}` : "no public IP"}</span></div>
      ${fw.ufw ? `<div class="row">${led("ok")}<span>Host firewall on</span></div>` : `<div class="row"><span class="badge" style="--c:var(--degraded)">ⓘ</span><span class="grow1">Host firewall off</span></div>`}
      <div class="row">${led(s.ssh_failures_24h ? "degraded" : "ok")}<span>${s.ssh_failures_24h ?? "?"} SSH failures (24 h)</span></div>
      <div class="row">${led(s.tunnel && s.tunnel.connections ? "ok" : "down")}<span>Cloudflare tunnel · ${s.tunnel ? s.tunnel.connections : "?"} connections</span></div>
      ${crowdsecRow(s.crowdsec)}
    </div>
    <div class="m2 sub" style="margin-bottom:4px">Public domains · certificate expires in</div>
    <div style="display:flex;flex-wrap:wrap;gap:2px 14px">${certs}</div>`);
}

function tailscale() {
  const t = S.tailscale;
  if (!t) return put("tailscale", `${bh("Tailscale")}<div class="empty">No Tailscale data.</div>`);
  put("tailscale", `${bh("Tailscale", `${t.devices.length} devices`)}<div class="list">${t.devices.map(d => {
    const exp = d.key_expiry ? T(d.key_expiry) : null, soon = exp && exp - Date.now() < 14 * 86400e3;
    return `<div class="row">${led(d.online ? "ok" : "ok", d.online ? "" : "off")}<span class="grow1">${esc(d.name)}</span>
      <span class="m right">${d.online ? "" : `${ago(d.last_seen)} · `}<span class="${soon ? "badge" : ""}" style="--c:var(--degraded)">${exp ? `key until ${exp.toLocaleDateString("en-GB", {day: "numeric", month: "short", year: "numeric"})}` : "key never expires"}</span></span></div>`;
  }).join("")}</div>`);
}

function containers() {
  const all = S.services, probes = all.flatMap(s => s.probes), up = probes.filter(p => p.status === "up").length;
  const ups = probes.map(p => p.uptime_24h).filter(x => x != null);
  const avg = ups.length ? (ups.reduce((a, b) => a + b, 0) / ups.length).toFixed(2) : "—";
  const group = (name, status, ctrs, prbs) => {
    const restarts = ctrs.reduce((a, c) => a + (c.restarts || 0), 0);
    return `<details><summary>${led(status)}<span class="grow1">${esc(name)}</span><span class="m">${restarts ? `<span class="badge" style="--c:var(--degraded)" title="restarts">↻${restarts}</span> ` : ""}${ctrs.length}</span></summary>
      ${ctrs.map(c => `<div class="ctr"><span title="${esc(c.name)}">${esc(cname(c))}</span> · ${esc(c.state)}${c.started_at && c.state === "running" ? ` · up ${dur(age(c.started_at))}` : ""} · ${c.restarts || 0} restarts${c.health ? ` · ${esc(c.health)}` : ""}</div>`).join("")}
      ${prbs.map(p => `<div class="ctr">${led(p.status === "up" ? "ok" : p.status === "down" ? "down" : "unknown")} ${link(`${S.kuma_url}/dashboard/${p.id}`, esc(p.name))} · ${p.ping ?? "—"} ms · ${p.uptime_24h ?? "—"} % 24 h</div>`).join("")}</details>`;
  };
  const other = S.other_containers || [];
  put("containers", `${bh("Containers", `${up}/${probes.length} probes up · ${avg} %`)}<div class="svcs">
    ${all.map(s => group(s.name, s.status, s.containers, s.probes)).join("")}
    ${other.length ? group("Other", "ok", other, []) : ""}</div>`);
}

function foot() {
  const errs = S.errors || [];
  put("foot", `<span class="${age(S.generated_at) > 60 ? "stale" : ""}">Updated ${stamp(S.generated_at)}${errs.length ? ` · <span title="${esc(errs.map(e => `${e.source}: ${e.error}`).join("\n"))}">${errs.length} data source error${errs.length > 1 ? "s" : ""}</span>` : ""}</span>
    <span>DogPenthouse · read-only · tailnet only</span>`);
}

// ------------------------------------------------------------------ phone: one summary line per block
const RANKS = ["ok", "maintenance", "degraded", "down"];
const worst = list => list.reduce((a, b) => RANKS.indexOf(b) > RANKS.indexOf(a) ? b : a, "ok");
const KEY_BLOCK = [["temp:", "server"], ["fill:", "server"], ["smart:", "server"], ["dkms", "server"], ["backup:", "backups"],
  ["apt-", "updates"], ["kev:", "security"], ["crowdsec", "security"], ["hermes:", "hermes"], ["ts:", "tailscale"]];
const levelOf = id => worst(S.overall.problems.filter(p => (KEY_BLOCK.find(([k]) => (p.key || "").startsWith(k)) || [])[1] === id).map(p => p.level));
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const SUMMARY = {
  media: () => {
    const r = S.media.requests || [], stuck = r.filter(x => x.state === "Stuck").length, p = (S.media.playing || []).length;
    return [stuck ? "degraded" : "ok", `${stuck ? `${stuck} stuck · ` : ""}${plural(r.length, "request")}${p ? ` · ${p} playing` : ""}`];
  },
  server: () => [levelOf("server"), `CPU ${pct(S.keys.cpu)} · ${S.keys.max_temp == null ? "—" : Math.round(S.keys.max_temp) + " °C"} · RAM ${pct(S.server.memory.percent)}`],
  backups: () => {
    const f = (n, x) => {
      const s = age(x.last_success);
      return s != null && s < 48 * 3600 ? `${n} ✓` : `${n} ${s == null ? "never" : Math.floor(s / 86400) + " d"} ✗`;
    };
    return [levelOf("backups"), `${f("local", S.backups.local)} · ${f("offsite", S.backups.offsite)}`];
  },
  updates: () => S.updates ? [levelOf("updates"), `${S.updates.items.length} available · ${S.overall.problems.some(p => p.title === "Security") ? "⚠ security" : "no security fix"}`]
    : ["unknown", "no data yet"],
  hermes: () => {
    const h = S.hermes, b = h.brief || {}, failed = h.tasks.filter(t => t.failed).length;
    return [h.gateway.active ? levelOf("hermes") : "down", `${!h.gateway.active ? "gateway stopped" : b.sent ? `brief ${hm(b.at)} ✓` : b.missed ? "brief missed ✗" : "brief due"}`
      + ` · ${failed ? plural(failed, "task") + " failed" : tokens(h.tokens.today.tokens) + " tokens today"}`];
  },
  game: () => {
    const g = S.game || [], on = g.filter(x => x.state === "Running"), players = on.reduce((a, x) => a + ((x.players || {}).online || 0), 0);
    const bad = g.some(x => x.state === "Crashed") || (S.game_health || []).some(x => x.status === "down");
    return [bad ? "down" : "ok", `${on.length}/${g.length} running · ${players} online`];
  },
  security: () => {
    const kev = S.overall.problems.filter(p => (p.key || "").startsWith("kev:")).length, v = S.security.vpn;
    const cs = S.security.crowdsec, csTxt = !cs ? "" : !cs.running ? " · CrowdSec down" : ` · ${cs.simulation ? "CrowdSec test week" : `${cs.local} banned`}`;
    return [v && v.ip ? levelOf("security") : "degraded", `${kev ? `⚠ ${kev} KEV hit${kev > 1 ? "s" : ""}` : "no KEV hit"} · ${v && v.ip ? `VPN ${v.country}` : "VPN down"}${csTxt}`];
  },
  tailscale: () => [levelOf("tailscale"), `${S.tailscale.devices.filter(d => d.online).length}/${S.tailscale.devices.length} online`],
  containers: () => {
    const pr = S.services.flatMap(s => s.probes);
    return [worst(S.services.map(s => s.status)), `${pr.filter(p => p.status === "up").length}/${pr.length} probes up`];
  },
};
// 3a: a block opens by itself when its LED is amber or red. A block opened or closed by hand stays
// that way on this device until its LED changes.
const store = (k, v) => { try { return v === undefined ? JSON.parse(localStorage.getItem(k)) : localStorage.setItem(k, JSON.stringify(v)); } catch { return null; } };
function isOpen(id, st) {
  const m = store("fold:" + id);
  return m && m.status === st ? m.open : st === "degraded" || st === "down";
}
document.addEventListener("click", e => {
  const b = e.target.closest(".fold");
  if (!b) return;
  const sec = b.parentElement, open = !sec.classList.contains("open");
  sec.classList.toggle("open", open);
  b.setAttribute("aria-expanded", open);
  store("fold:" + sec.id, {open, status: b.dataset.status});
});

// ------------------------------------------------------------------ refresh
function render() {
  if (!S) return;
  const open = new Set([...document.querySelectorAll("#containers details[open] .grow1")].map(e => e.textContent));
  for (const f of [overview, media, server, backups, updates, hermes, game, security, tailscale, containers, foot]) {
    try { f(); } catch (e) { console.error(f.name, e); }
  }
  document.querySelectorAll("#containers details").forEach(d => { if (open.has(d.querySelector(".grow1").textContent)) d.open = true; });
  wireCharts();
}

async function load(name) {
  const r = await fetch(`data/${name}.json`, {cache: "no-store"});
  if (!r.ok) throw new Error(`${name}: HTTP ${r.status}`);
  return r.json();
}
async function tick(withHistory) {
  try {
    S = await load("status");
    if (withHistory || !H) H = await load("history").catch(() => H);
  } catch (e) {
    $("foot").innerHTML = `<span class="stale">Cannot read the data: ${esc(e.message)}</span>`;
  }
  render();
}
let n = 0;
tick(true);
setInterval(() => tick(++n % 6 === 0), 10000);
setInterval(() => S && foot(), 1000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(true); });   // phone back from background
