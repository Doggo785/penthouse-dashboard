"""Collector entry point.

    python3 -m collector                 run forever (systemd)
    python3 -m collector --once          one pass, print a summary, write the files
    python3 -m collector maint on "<reason>" <duration>   declare a Maintenance (e.g. 45m, 2h)
    python3 -m collector maint off | status
"""

import argparse
import datetime as dt
import os
import re
import sys
import time
from pathlib import Path

from . import containers, history, host, kuma, media, ops, status
from .util import Every, iso, local_now, now, parse_time, read_json, write_json

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get("PENTHOUSE_DASHBOARD_CONFIG",
                             Path.home() / ".config/penthouse-dashboard/config.json"))
STATE_DIR = Path(os.environ.get("PENTHOUSE_DASHBOARD_STATE", Path.home() / ".local/state/penthouse-dashboard"))
FAST, HISTORY_EVERY = 10, 60


def load_config():
    cfg = read_json(CONFIG)
    if cfg is None:
        sys.exit("missing or invalid config: %s (copy config.example.json)" % CONFIG)
    cfg.setdefault("output_dir", str(ROOT.parent / "web/data"))
    return cfg


def manual_maintenance():
    m = read_json(STATE_DIR / "maintenance.json")
    if m and parse_time(m.get("until")) and parse_time(m["until"]) > now():
        return m
    return None


class Collector:
    def __init__(self, cfg):
        self.cfg = cfg
        self.every = Every()
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.state = read_json(STATE_DIR / "state.json", {})
        self.history = history.History(STATE_DIR / "history.sqlite")
        self.keys = media.Keys(cfg["media_dir"])
        self.last_history = 0
        self.out = Path(cfg["output_dir"])

    # ---------------------------------------------------------------- one pass

    def cycle(self):
        cfg, E, errors, t_now = self.cfg, self.every, [], now()
        get = lambda name, sec, fn: E.get(name, sec, fn, errors)      # noqa: E731

        probes = get("kuma", 0, lambda: kuma.probes(cfg["kuma_db"])) or []
        pby = {p["name"]: p for p in probes}
        ctrs = get("containers", 0, containers.containers) or []

        up = host.uptime()
        server = {
            "cpu": get("cpu", 0, host.cpu), "memory": get("memory", 0, host.memory),
            "cpu_temp": get("cpu_temp", 0, host.cpu_temp), "gpu": get("gpu", 0, host.gpu),
            "network": get("network", 0, host.network), "uptime": up,
            "boot": iso(t_now - dt.timedelta(seconds=up)),
            "disks": get("disks", 300, lambda: host.disks(cfg["disks"])) or [],
            "media_pool": get("media_pool", 60, lambda: host.media_pool(cfg["media_pool"])) if cfg.get("media_pool") else None,
            "nvidia_driver": get("nvidia_driver", 3600, host.nvidia_driver_ready),
        }
        m = {
            "requests": get("requests", 90, lambda: media.requests(
                self.keys, cfg["links"]["requests"], self.state.setdefault("stalls", {}))),
            "playing": get("playing", 0, lambda: media.now_playing(self.keys)),
            "recent": get("recent", 600, lambda: media.recently_added(self.keys)),
            "upcoming": get("upcoming", 1800, lambda: media.upcoming(self.keys)),
            "qbittorrent": get("qbittorrent", 0, media.qbittorrent),
        }
        sec = {
            "vpn": get("vpn", 300, ops.vpn), "firewall": get("firewall", 600, ops.firewall),
            "ssh_failures_24h": get("ssh", 600, host.ssh_failures),
            "certificates": get("certs", 6 * 3600, lambda: ops.certificates(cfg["domains"])),
            "tunnel": get("tunnel", 60, lambda: ops.tunnel(cfg["cloudflared_metrics"])),
            "kev": get("kev", 6 * 3600, lambda: ops.kev_hits(cfg["hermes_veille_config"])),
            "crowdsec": get("crowdsec", 30, ops.crowdsec),
        }
        herm = get("hermes", 55, lambda: ops.hermes(cfg["hermes_home"], cfg["hermes_brief_job"],
                                                    cfg["hermes_brief_deadline"]))
        panel = get("pelican", 600, ops.pelican_names)
        games = get("game", 55, lambda: ops.game_servers(ctrs, cfg["mc_router_routes"], cfg.get("game_names", {}), panel)) or []
        ts = get("tailscale", 55, ops.tailscale)
        backups = get("backups", 600, ops.backups)
        upd = get("updates", 300, lambda: ops.updates(cfg["server_watch_output"]))

        # ---- Service health
        extra = {}
        if herm and not herm["gateway"]["active"]:
            extra.setdefault("Hermes", []).append("gateway stopped")
        for g in games:
            if g["state"] == "Crashed":
                extra.setdefault("Game servers", []).append("%s crashed" % g["name"])
        if sec["vpn"] is None or not (sec["vpn"] or {}).get("ip"):
            extra.setdefault("gluetun", []).append("no public IP through the VPN")
        if probes and all(p["status"] == "stale" for p in probes if p["type"] != "push"):
            extra.setdefault("Uptime Kuma", []).append("no probe result for several minutes")
        manual = manual_maintenance()
        boot = parse_time(server["boot"])
        svcs = status.services(cfg["services"], pby, ctrs, extra, t_now, boot, manual, self.state)
        status.track_incidents(svcs, self.history, t_now, self.state)

        # ---- other Problems (all Degraded)
        other = self.other_problems(server, pby, backups, upd, sec, herm, ts, t_now)
        ov = status.overall(svcs, other, t_now, self.state)
        start = parse_time(self.state.get("history_start")) or t_now
        ov.update(status.counter(self.history.incidents(), t_now, start))
        ov["maintenance"] = manual

        known = {c["name"] for s in svcs for c in s["containers"]}
        disks = server["disks"]
        temps = [t for t in [server["cpu_temp"], (server["gpu"] or {}).get("temp")] + [d["temp"] for d in disks] if t]
        free_disk = next((d for d in disks if d["mount"] == cfg.get("free_disk_mount", "/srv/data")), None)
        snap = {
            "generated_at": iso(t_now), "version": 1, "overall": ov,
            "keys": {"cpu": (server["cpu"] or {}).get("percent"), "max_temp": max(temps) if temps else None,
                     "free_disk": free_disk and free_disk["free"], "free_disk_mount": free_disk and free_disk["mount"],
                     "media_free": (server.get("media_pool") or {}).get("usable"),
                     "media_percent": (server.get("media_pool") or {}).get("percent"),
                     "watching": len(m["playing"] or [])},
            "services": svcs,
            "other_containers": [c for c in ctrs if c["name"] not in known],
            "server": server, "media": m, "security": sec, "hermes": herm, "game": games,
            "tailscale": ts, "backups": backups, "updates": upd,
            "game_health": [{"name": n, "status": _worst([pby[x]["status"] for x in names if x in pby])}
                            for n, names in cfg.get("game_health", {}).items()],
            "links": cfg["links"], "kuma_url": cfg["kuma_url"], "errors": errors,
        }
        write_json(self.out / "status.json", snap)

        if time.monotonic() - self.last_history >= HISTORY_EVERY:
            self.last_history = time.monotonic()
            self.record(server, probes, t_now)
        self.save_state()
        return snap

    def other_problems(self, server, pby, backups, upd, sec, herm, ts, t_now):
        cfg, out = self.cfg, []
        kl = lambda name: ("%s/dashboard/%s" % (cfg["kuma_url"], pby[name]["id"])) if name in pby else None  # noqa: E731
        hot = self.state.setdefault("hot_since", {})

        def sustained(key, value, limit, minutes=10):
            if value is None or value <= limit:
                hot.pop(key, None)
                return False
            return t_now - parse_time(hot.setdefault(key, iso(t_now))) >= dt.timedelta(minutes=minutes)

        if sustained("cpu", server["cpu_temp"], 85):
            out.append(("temp:cpu", "degraded", "CPU temperature", "%.0f °C for 10 min" % server["cpu_temp"], None))
        gt = (server["gpu"] or {}).get("temp")
        if sustained("gpu", gt, 85):
            out.append(("temp:gpu", "degraded", "GPU temperature", "%.0f °C for 10 min" % gt, None))
        for d in server["disks"]:
            # shortcut: smartd logs disk temperature every 30 min, so one hot reading counts as sustained
            if d["temp"] and d["temp"] > 50:
                out.append(("temp:" + d["mount"], "degraded", "Disk temperature", "%s at %d °C" % (d["name"], d["temp"]), None))
            if d["percent"] and d["percent"] > 85:
                out.append(("fill:" + d["mount"], "degraded", "Disk space", "%s %s is %.0f %% full" % (d["name"], d["mount"], d["percent"]), None))
            if d["bad_sectors"]:
                out.append(("smart:" + d["mount"], "degraded", "Disk failing",
                            "%s: %s reallocated, %s pending, %s uncorrectable sectors" % (
                                d["name"], d["reallocated"], d["pending"], d["uncorrectable"]), kl(cfg["smart_probe"])))
        sp = pby.get(cfg["smart_probe"])
        if sp and sp["status"] == "down":
            out.append(("smart:failed", "degraded", "SMART failed", sp["msg"], kl(cfg["smart_probe"])))
        nd = server["nvidia_driver"]
        if nd and not nd["ok"]:
            out.append(("dkms", "degraded", "NVIDIA driver", "not built for kernel %s" % nd["kernel"], None))

        for kind, label in (("local", "Local backup"), ("offsite", "Offsite backup")):
            b = (backups or {}).get(kind) or {}
            last = parse_time(b.get("last_success"))
            if backups and (not last or t_now - last > dt.timedelta(hours=48)):
                cause = "last success %s" % (_ago(last, t_now) if last else "not in the last 21 days")
                if b.get("last_error"):
                    cause += " · " + b["last_error"]
                out.append(("backup:" + kind, "degraded", label, cause, cfg["links"].get("backup_heartbeat"),
                            iso(last + dt.timedelta(hours=48)) if last else None))

        for h in sec.get("kev") or []:
            out.append(("kev:" + h["cve"], "degraded", "Security", "%s exploited (%s) · %s" % (
                h["cve"], ", ".join(h["match"]), h["name"]), h["link"], h["added"] + "T00:00:00Z"))
        cs = sec.get("crowdsec")
        if cs:
            if not cs["running"]:
                out.append(("crowdsec", "degraded", "CrowdSec", "CrowdSec engine stopped: no detection, no community list", None))
            elif not cs["firewall"]:
                out.append(("crowdsec:fw", "degraded", "CrowdSec", "CrowdSec firewall bouncer stopped: nothing is blocked at the firewall", None))
            if cs["running"] and cs.get("stale"):
                out.append(("crowdsec:bouncer", "degraded", "CrowdSec",
                            "CrowdSec bouncer not syncing for 3+ min: %s (new bans not applied there)" % ", ".join(cs["stale"]), None))
            since = parse_time(cs.get("since"))
            if cs["running"] and since and t_now - since > dt.timedelta(minutes=15) and not cs.get("caddy_logs"):
                out.append(("crowdsec:logs", "degraded", "CrowdSec",
                            "CrowdSec is not reading Caddy logs: web detection blind (WAF only)", None))
            pull = parse_time(cs.get("capi_pull"))
            if cs["running"] and pull and t_now - pull > dt.timedelta(hours=6):
                out.append(("crowdsec:capi", "degraded", "CrowdSec", "community blocklist not refreshed for %s" % _ago(pull, t_now), None,
                            iso(pull + dt.timedelta(hours=6))))
        overdue = [i for i in (upd or {}).get("items", []) if i.get("security") and i.get("first_seen")
                   and t_now - parse_time(i["first_seen"]) > dt.timedelta(hours=24)]
        if overdue:
            out.append(("apt-security", "degraded", "Security", "Debian security fix pending for more than 24 h: %s"
                        % ", ".join(i["what"] for i in overdue[:4]), None,
                        iso(min(parse_time(i["first_seen"]) for i in overdue) + dt.timedelta(hours=24))))

        if herm:
            b = herm.get("brief") or {}
            if b.get("missed"):
                out.append(("hermes:brief", "degraded", "Hermes", "morning brief not sent by %s" % cfg["hermes_brief_deadline"], None))
            for t in herm["tasks"]:
                if t["failed"]:
                    out.append(("hermes:" + t["name"], "degraded", "Hermes", "task “%s” failed%s" % (
                        t["name"], ": " + t["error"] if t["error"] else ""), None))
        for d in (ts or {}).get("devices", []):
            exp = parse_time(d.get("key_expiry"))
            if exp and exp - t_now < dt.timedelta(days=14):
                out.append(("ts:" + d["name"], "degraded", "Tailscale", "%s key expires %s" % (
                    d["name"], exp.astimezone().strftime("%d %b")), cfg["links"].get("tailscale")))
        mp = server.get("media_pool")
        if mp and mp.get("usable") is not None and mp["usable"] < 100 * 10**9:
            out.append(("fill:media", "degraded", "Media space", "%.0f GB left for films and series" % (mp["usable"] / 1e9), None))
        return out

    # ---------------------------------------------------------------- history

    def record(self, server, probes, t_now):
        cpu, mem, net, gpu = server["cpu"] or {}, server["memory"] or {}, server["network"] or {}, server["gpu"] or {}
        temps = [d["temp"] for d in server["disks"] if d["temp"]]
        values = {"cpu": cpu.get("percent"), "ram": mem.get("percent"), "t_cpu": server["cpu_temp"],
                  "t_gpu": gpu.get("temp"), "t_disk": max(temps) if temps else None, "gpu": gpu.get("percent"),
                  "net_in": net.get("in"), "net_out": net.get("out"),
                  "vpn_in": net.get("vpn_in"), "vpn_out": net.get("vpn_out")}
        for d in server["disks"]:
            values["fill:" + d["mount"]] = d["percent"]
        self.history.add(values, t_now.timestamp())
        if self.state.get("purged") != local_now().date().isoformat():
            self.history.purge()
            self.state["purged"] = local_now().date().isoformat()

        hist = {k: self.history.series(k) for k in ("cpu", "ram", "t_cpu", "t_gpu", "t_disk", "gpu",
                                                     "net_in", "net_out", "vpn_in", "vpn_out")}
        hist["fill"], hist["forecast"] = {}, {}
        for d in server["disks"]:
            pts = self.history.daily("fill:" + d["mount"])
            hist["fill"][d["mount"]] = pts
            hist["forecast"][d["mount"]] = forecast(pts)
        crit = {s["name"]: s["probes"][0] for s in self.cfg["services"] if s.get("probes") and s["tier"] == "critical"}
        ids = {p["name"]: p["id"] for p in probes}
        series = kuma.response_series(self.cfg["kuma_db"], [ids[n] for n in crit.values() if n in ids])
        hist["response"] = {svc: sorted(series.get(ids.get(n), {}).items()) for svc, n in crit.items()}
        hist["generated_at"] = iso(t_now)
        write_json(self.out / "history.json", hist)

    def save_state(self):
        write_json(STATE_DIR / "state.json", self.state)

    def backfill(self):
        """First start: rebuild past Incidents from Uptime Kuma so the day counter is right at once."""
        if self.state.get("history_start"):
            return
        names, probes = {}, kuma.probes(self.cfg["kuma_db"])
        ids = {p["name"]: p["id"] for p in probes}
        for s in self.cfg["services"]:
            if s["tier"] == "critical":
                for n in s.get("probes", []):
                    if n in ids:
                        names[ids[n]] = s["name"]
        tr = kuma.transitions(self.cfg["kuma_db"], list(names))
        marks = host.past_maintenance(self.cfg["backup_dir"])
        self.history.import_incidents(status.backfill_incidents(tr, names, marks))
        self.state["history_start"] = iso(tr[0][2] if tr else now())
        self.save_state()


def forecast(points):
    """Least squares on daily fill % -> days until full (None if not filling or too little data)."""
    if len(points) < 3:
        return None
    xs, ys = [p[0] / 86400 for p in points], [p[1] for p in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    var = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / var if var else 0
    if slope <= 0:
        return {"days_to_full": None, "per_day": round(slope, 4)}
    return {"days_to_full": round((100 - ys[-1]) / slope), "per_day": round(slope, 4)}


def _worst(statuses):
    """Several probes behind one name (e.g. Wings API + SFTP) -> one LED status."""
    if not statuses:
        return "unknown"
    if "down" in statuses:
        return "down"
    return "ok" if all(s == "up" for s in statuses) else ("maintenance" if "maintenance" in statuses else "unknown")


def _ago(t, t_now):
    h = (t_now - t).total_seconds() / 3600
    return "%d h ago" % h if h < 48 else "%d days ago" % (h // 24)


def _changed(stamp):
    return any(f.stat().st_mtime > stamp for f in ROOT.glob("*.py"))


def maint(args):
    path = STATE_DIR / "maintenance.json"
    if args.action == "on":
        m = re.fullmatch(r"(\d+)\s*(m|min|h)", args.duration or "")
        if not m:
            sys.exit("duration like 45m or 2h")
        delta = dt.timedelta(minutes=int(m.group(1))) if m.group(2) != "h" else dt.timedelta(hours=int(m.group(1)))
        write_json(path, {"reason": args.reason, "start": iso(now()), "until": iso(now() + delta)})
        print("Maintenance until %s: %s" % ((now() + delta).astimezone().strftime("%H:%M"), args.reason))
    elif args.action == "off":
        path.unlink(missing_ok=True)
        print("Maintenance ended")
    else:
        m = manual_maintenance()
        print("Maintenance until %s: %s" % (parse_time(m["until"]).astimezone().strftime("%H:%M"), m["reason"])
              if m else "No maintenance")


def main():
    ap = argparse.ArgumentParser(prog="collector")
    ap.add_argument("--once", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    mp = sub.add_parser("maint")
    mp.add_argument("action", choices=("on", "off", "status"))
    mp.add_argument("reason", nargs="?", default="maintenance")
    mp.add_argument("duration", nargs="?")
    a = ap.parse_args()
    if a.cmd == "maint":
        return maint(a)

    c = Collector(load_config())
    c.backfill()
    if a.once:
        host.cpu(), host.network()          # prime the rate counters
        time.sleep(2)
        snap = c.cycle()
        ov = snap["overall"]
        print("%s · %d problem(s) · %d days without incident (record %d)" % (
            ov["word"], len(ov["problems"]), ov["days"], ov["record"]))
        for p in ov["problems"]:
            print("  [%s] %s — %s" % (p["level"], p["title"], p["cause"]))
        for e in snap["errors"]:
            print("  source error %s: %s" % (e["source"], e["error"]))
        return 0
    started = time.time()
    while True:
        t0 = time.monotonic()
        try:
            c.cycle()
        except Exception as exc:                # noqa: BLE001 - keep running, systemd logs it
            print("cycle failed: %r" % exc, file=sys.stderr, flush=True)
        if _changed(started):
            print("code changed on disk, restarting", flush=True)
            return 0                            # systemd (Restart=always) starts the new code
        time.sleep(max(1, FAST - (time.monotonic() - t0)))


if __name__ == "__main__":
    sys.exit(main())
