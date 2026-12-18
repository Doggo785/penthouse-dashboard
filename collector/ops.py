"""Backups, updates, Hermes, game servers, security and Tailscale."""

import datetime as dt
import json
import re
import socket
import sqlite3
import ssl
import time
from pathlib import Path

from .util import http_json, http_text, iso, local_now, now, parse_time, read_json, run

KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"


# ------------------------------------------------------------------ backups

def backups(unit="penthouse-backup"):
    """Last runs of the nightly backup (local, then offsite), read from its journal."""
    out = run(["journalctl", "-u", unit, "--since", "-21d", "--no-pager", "-q", "-o", "json",
               "--output-fields=MESSAGE,_SYSTEMD_UNIT,SYSLOG_IDENTIFIER"], timeout=60)
    local = {"last_success": None, "duration": None, "size": None, "last_error": None}
    off = {"last_success": None, "nights": None, "check_ok": None, "last_error": None, "last_attempt": None}
    start = off_start = None
    for line in out.splitlines():
        e = json.loads(line)
        msg = e.get("MESSAGE") or ""
        if isinstance(msg, list):           # journald sends non-UTF-8 messages as byte lists
            msg = bytes(msg).decode("utf-8", "replace")
        t = dt.datetime.fromtimestamp(int(e["__REALTIME_TIMESTAMP"]) / 1e6, dt.timezone.utc)
        if msg.startswith("Sauvegarde DogPenthouse"):
            start = t
        elif msg.strip() == "==> Terminé" and start:
            local.update(last_success=iso(t), duration=round((t - start).total_seconds()), last_error=None)
        elif msg.startswith("Taille") and start:          # printed right after "Terminé"
            local["size"] = msg.split(":", 1)[1].strip()
        elif msg.startswith("==> Offsite:"):
            off_start, nights, check = t, None, None
            off["last_attempt"] = iso(t)
        elif "copie B2" in msg:
            nights = int(re.search(r"(\d+)", msg).group(1)) if re.search(r"\d+", msg) else None
        elif "no errors were found" in msg:
            check = True
        elif msg.strip() == "==> Offsite terminé" and off_start:
            off.update(last_success=iso(t), nights=nights, check_ok=check, last_error=None)
        elif e.get("SYSLOG_IDENTIFIER") == "penthouse-offsite.sh" and re.search(
                r"unable to create|Fatal|failed|error", msg, re.I) and "retrying" not in msg \
                and "unable to open cache" not in msg:
            off["last_error"] = msg[:160]
        elif e.get("SYSLOG_IDENTIFIER") == "penthouse-backup.sh" and msg.lstrip().startswith("✗"):
            local["last_error"] = msg.strip()[:160]
    return {"local": local, "offsite": off}


# ------------------------------------------------------------------ updates

def updates(path):
    """server-watch's machine-readable output (written at each `maj` run)."""
    d = read_json(path)
    if d is None:
        raise RuntimeError("no server-watch output at %s" % path)
    return d


# ------------------------------------------------------------------ Hermes

def hermes(home, brief_job, deadline):
    st = run(["systemctl", "show", "hermes-gateway", "--timestamp=unix",
              "-p", "ActiveState", "-p", "ActiveEnterTimestamp"], check=False)
    props = dict(l.split("=", 1) for l in st.splitlines() if "=" in l)
    since = props.get("ActiveEnterTimestamp", "").lstrip("@")
    gateway = {"active": props.get("ActiveState") == "active",
               "since": iso(parse_time(float(since))) if since.isdigit() else None}

    jobs = json.loads(Path(home, "cron/jobs.json").read_text())["jobs"]
    today = local_now().date()
    tasks, brief = [], None
    for j in jobs:
        if not j.get("enabled"):
            continue
        last = parse_time(j.get("last_run_at"))
        failed = (j.get("last_status") not in (None, "ok")) or bool(j.get("last_delivery_error")) \
            or (j.get("failure_streak") or 0) > 0
        tasks.append({"name": j["name"], "schedule": j.get("schedule_display"),
                      "next": j.get("next_run_at"), "last": iso(last), "last_status": j.get("last_status"),
                      "failed": failed, "error": (j.get("last_error") or j.get("last_delivery_error") or "")[:160]})
        if j["name"] == brief_job:
            sent = bool(last and last.astimezone().date() == today and not failed)
            hh, mm = (int(x) for x in deadline.split(":"))
            brief = {"sent": sent, "at": iso(last) if sent else None, "failed": failed,
                     "missed": not sent and local_now().time() >= dt.time(hh, mm)}
    tasks.sort(key=lambda t: t["next"] or "9999")

    midnight = local_now().replace(hour=0, minute=0, second=0, microsecond=0)
    monday = midnight - dt.timedelta(days=midnight.weekday())
    with sqlite3.connect("file:%s?mode=ro" % Path(home, "state.db"), uri=True, timeout=5) as c:
        def total(since):
            r = c.execute("select coalesce(sum(input_tokens + output_tokens), 0), "
                          "coalesce(sum(estimated_cost_usd), 0) from sessions where started_at >= ?",
                          (since.timestamp(),)).fetchone()
            return {"tokens": r[0], "cost_usd": round(r[1], 2)}
        tokens = {"today": total(midnight), "week": total(monday)}
    return {"gateway": gateway, "brief": brief, "tasks": tasks, "tokens": tokens}


# ------------------------------------------------------------------ game servers

def _varint(n):
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def _read_varint(s):
    n = shift = 0
    while True:
        b = s.recv(1)
        if not b:
            raise ConnectionError("closed")
        n |= (b[0] & 0x7F) << shift
        shift += 7
        if not b[0] & 0x80:
            return n


def minecraft_players(host, port, name, timeout=3):
    """Minecraft Server List Ping: players online and the sample of their names."""
    with socket.create_connection((host, port), timeout) as s:
        hs = _varint(0) + _varint(767) + _varint(len(name)) + name.encode() + port.to_bytes(2, "big") + _varint(1)
        s.sendall(_varint(len(hs)) + hs + b"\x01\x00")
        _read_varint(s)
        _read_varint(s)
        size, data = _read_varint(s), b""
        while len(data) < size:
            chunk = s.recv(size - len(data))
            if not chunk:
                break
            data += chunk
    p = json.loads(data.decode("utf-8", "replace")).get("players") or {}
    return {"online": p.get("online", 0), "max": p.get("max"),
            "names": sorted(x.get("name", "?") for x in p.get("sample") or [])}


def pelican_names(db_container="pelican-db"):
    """Server names as set in the Pelican panel, by container name (the server's uuid)."""
    out = run(["docker", "exec", db_container, "psql", "-U", "pelican", "-d", "panel", "-tAc",
               "select uuid, name from servers"], timeout=15)
    return dict(line.split("|", 1) for line in out.splitlines() if "|" in line)


def game_servers(ctrs, routes_file, names, panel_names=None):
    """Pelican servers: Running / Stopped / Crashed, players, CPU, RAM, join address."""
    from .containers import failing
    routes = (read_json(routes_file, {}) or {}).get("mappings") or {}
    by_port = {}
    for hostname, backend in routes.items():
        h, _, p = backend.rpartition(":")
        by_port[int(p)] = (hostname, h)
    out = []
    for c in ctrs:
        if not c["pelican"]:
            continue
        hostname, backend = next((by_port[p] for p in c["ports"] if p in by_port), (None, None))
        state = "Running" if c["state"] == "running" else ("Crashed" if failing(c) else "Stopped")
        s = {"name": names.get(hostname) or (panel_names or {}).get(c["name"])
                or (hostname.split(".")[0].capitalize() if hostname else c["name"][:8]),
             "container": c["name"], "state": state, "address": hostname, "cpu": c["cpu"], "mem": c["mem"],
             "players": None, "since": c["started_at"]}
        if state == "Running" and backend:
            port = next(p for p in c["ports"] if p in by_port)
            try:
                s["players"] = minecraft_players(backend, port, hostname)
            except OSError:
                pass        # still starting: no player count yet
        out.append(s)
    return sorted(out, key=lambda s: (s["state"] != "Running", s["name"]))


# ------------------------------------------------------------------ security

def vpn():
    out = run(["docker", "exec", "gluetun", "wget", "-qO-", "-T", "5",
               "http://127.0.0.1:8000/v1/publicip/ip"], timeout=15)
    d = json.loads(out)
    return {"ip": d.get("public_ip"), "country": d.get("country"), "city": d.get("city")}


def firewall():
    def active(unit):
        return run(["systemctl", "is-active", unit], check=False).strip() == "active"
    return {"ufw": active("ufw"), "crowdsec": active("crowdsec"), "fail2ban": active("fail2ban")}


_METRIC = re.compile(r'^(\w+)(?:\{([^}]*)\})?\s+(\S+)$')
_LABEL = re.compile(r'(\w+)="([^"]*)"')


_BOUNCER_SEEN = {}   # kind -> (poll counter, time it last changed): a bouncer whose counter stops moving is stuck


def _listening(port, host="127.0.0.1"):
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def _bouncer_kind(name):
    return "Caddy" if name.startswith("caddy") else "firewall" if name.startswith("cs-firewall-bouncer") else name


def crowdsec(metrics_url="http://127.0.0.1:6060/metrics"):
    """CrowdSec engine (S8): services, test week, bans and alerts, read from its Prometheus endpoint.
    None when CrowdSec is not installed. Simulated (test week) decisions are counted like real ones:
    while simulation is on, every local ban is a would-be ban."""
    if not Path("/etc/crowdsec/simulation.yaml").exists():
        return None

    def active(unit):
        return run(["systemctl", "is-active", unit], check=False).strip() == "active"

    try:
        sim = bool(re.search(r"^simulation:\s*true", Path("/etc/crowdsec/simulation.yaml").read_text(), re.M))
    except OSError:
        sim = None
    out = {"running": active("crowdsec"), "firewall": active("crowdsec-firewall-bouncer"), "simulation": sim,
           "community": 0, "local": 0, "alerts": 0, "top": [], "capi_pull": None, "bouncers": {},
           "caddy_logs": 0, "since": None}
    if not out["running"]:
        return out
    reasons = {}
    for line in http_text(metrics_url, timeout=5).splitlines():
        m = _METRIC.match(line)
        if not m:
            continue
        name, labels, value = m.group(1), dict(_LABEL.findall(m.group(2) or "")), float(m.group(3))
        if name == "cs_active_decisions":
            origin = labels.get("origin", "")
            if origin == "CAPI" or origin.startswith("lists"):
                out["community"] += int(value)
            else:
                out["local"] += int(value)
        elif name == "cs_alerts":
            out["alerts"] += int(value)
            r = labels.get("reason", "?").split("/")[-1]
            reasons[r] = reasons.get(r, 0) + int(value)
        elif name == "cs_capi_last_pull_timestamp" and value > 0:
            out["capi_pull"] = iso(dt.datetime.fromtimestamp(value, dt.timezone.utc))
        elif name == "cs_filesource_hits_total" and "caddy-data" in labels.get("source", ""):
            out["caddy_logs"] += 1
        elif name == "cs_lapi_bouncer_requests_total":
            b = labels.get("bouncer", "?")
            out["bouncers"][b] = out["bouncers"].get(b, 0) + int(value)
    out["top"] = [r for r, _ in sorted(reasons.items(), key=lambda x: -x[1])[:3]]
    # Service start time: Caddy log files only show up in the metrics after their first line is read.
    ts = run(["systemctl", "show", "-p", "ActiveEnterTimestampMonotonic", "--value", "crowdsec"], check=False).strip()
    try:
        out["since"] = iso(now() - dt.timedelta(seconds=time.monotonic() - int(ts) / 1e6))
    except ValueError:
        out["since"] = None
    # Bouncers poll every 10-15 s. Expected: the firewall one, and Caddy's once the tunnel entry (:8880) exists.
    counts = {}
    for b, c in out["bouncers"].items():
        counts[_bouncer_kind(b)] = counts.get(_bouncer_kind(b), 0) + c
    expected = set(counts) | ({"firewall"} if out["firewall"] else set()) | ({"Caddy"} if _listening(8880) else set())
    t, out["stale"] = now(), []
    for k in sorted(expected):
        c, prev = counts.get(k, -1), _BOUNCER_SEEN.get(k)
        if prev is None or prev[0] != c:
            _BOUNCER_SEEN[k] = (c, t)
        elif (t - prev[1]).total_seconds() > 180:
            out["stale"].append(k)
    return out


def cert_days(domain, timeout=8):
    ctx = ssl.create_default_context()
    with socket.create_connection((domain, 443), timeout) as raw, ctx.wrap_socket(raw, server_hostname=domain) as s:
        end = dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(s.getpeercert()["notAfter"]), dt.timezone.utc)
    return (end - now()).days


def certificates(domains):
    out = []
    for d in domains:
        try:
            out.append({"domain": d, "days": cert_days(d)})
        except (OSError, ssl.SSLError, ValueError) as exc:
            out.append({"domain": d, "days": None, "error": str(exc)[:120]})
    return out


def tunnel(metrics_url):
    text = http_text(metrics_url, timeout=5)
    m = re.search(r"^cloudflared_tunnel_ha_connections\s+([\d.]+)", text, re.M)
    return {"connections": int(float(m.group(1))) if m else 0}


def kev_hits(veille_config, days=7):
    """CISA KEV entries added in the last `days` that match Hermes' stack keywords."""
    kws = [k.lower() for k in (read_json(veille_config, {}) or {}).get("kev_alert_keywords", [])]
    vulns = http_json(KEV_URL, timeout=30)["vulnerabilities"]
    since = (now() - dt.timedelta(days=days)).date().isoformat()
    hits = []
    for v in vulns:
        if v.get("dateAdded", "") < since:
            continue
        txt = ("%s %s %s" % (v["vendorProject"], v["product"], v["vulnerabilityName"])).lower()
        match = [k for k in kws if re.search(r"\b" + re.escape(k) + r"\b", txt)]
        if match:
            hits.append({"cve": v["cveID"], "name": v["vulnerabilityName"], "added": v["dateAdded"],
                         "match": match, "link": "https://nvd.nist.gov/vuln/detail/" + v["cveID"]})
    return hits


# ------------------------------------------------------------------ Tailscale

def tailscale():
    d = json.loads(run(["tailscale", "status", "--json"]))
    devices = []
    for p in [d["Self"]] + list((d.get("Peer") or {}).values()):
        devices.append({"name": p.get("HostName"), "os": p.get("OS"), "online": bool(p.get("Online")) or p is d["Self"],
                        "last_seen": p.get("LastSeen"), "key_expiry": p.get("KeyExpiry"),
                        "self": p is d["Self"]})
    return {"state": d.get("BackendState"), "devices": devices}
