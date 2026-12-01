"""The status model: Service health, Maintenance, Incidents and the overall Status.

Vocabulary (see the project glossary): a Service is judged from the user's side. A Critical
Service failing makes the overall Status Down, a Background Service only Degraded.
Maintenance hides a Down for at most 2 hours; an Incident is a Down of 5 minutes or more
outside Maintenance.
"""

import datetime as dt
import re

from .containers import failing
from .util import iso, parse_time

RANK = {"ok": 0, "maintenance": 1, "degraded": 2, "down": 3}
MAINTENANCE_MAX = dt.timedelta(hours=2)
INCIDENT_AFTER = dt.timedelta(minutes=5)
SETTLE = dt.timedelta(minutes=1)    # a window closes once the Service is seen OK this long after it opened


def _since(state, key, t_now):
    return state.setdefault("since", {}).setdefault(key, iso(t_now))


def services(cfg, probes, ctrs, extra, t_now, boot, manual, state):
    """Evaluate every configured Service.

    probes: Kuma monitors by name; ctrs: containers; extra: {service: [cause, ...]} from other
    checks (Hermes gateway, crashed game servers...); boot: boot time; manual: active manual
    Maintenance {"reason", "until"} or None; state: persisted dict (updated in place).
    """
    closed = state.setdefault("maint_closed", {})
    out = []
    for s in cfg:
        mine = [c for c in ctrs if any(re.search(p, c["name"]) for p in s.get("containers", []))]
        if s.get("pelican_servers"):
            mine += [c for c in ctrs if c["pelican"]]
        prb = [probes[n] for n in s.get("probes", []) if n in probes]
        trusted = [p for p in prb if p["status"] in ("up", "down", "pending", "maintenance")]
        causes = []
        if trusted:
            causes += ["%s: %s" % (p["name"], p["msg"] or "not answering") for p in trusted if p["status"] == "down"]
        else:       # no probe, or Kuma silent: fall back on the Containers
            causes += ["%s %s" % (c["name"], failing(c)) for c in mine if failing(c) and not c["pelican"]]
            if s.get("containers") and not mine:
                causes.append("no container found")
        causes += extra.get(s["name"], [])

        # Maintenance windows: reboot, a Container recreated (deploy), or declared by hand
        windows = []
        if boot and t_now - boot < MAINTENANCE_MAX:
            windows.append((boot, "reboot"))
        created = [parse_time(c["created"]) for c in mine if c.get("created")]
        recent = [t for t in created if t_now - t < MAINTENANCE_MAX]
        if recent:
            windows.append((max(recent), "redeploy"))
        window = max(windows, key=lambda w: w[0]) if windows else None
        if window and closed.get(s["name"]) == iso(window[0]):
            window = None
        maint_reason = None
        if manual:
            maint_reason = manual.get("reason") or "maintenance"
        elif any(p["status"] == "maintenance" for p in trusted):
            maint_reason = "Uptime Kuma maintenance"
        elif window:
            maint_reason = window[1]

        if causes:
            status = "maintenance" if maint_reason else ("down" if s["tier"] == "critical" else "degraded")
        else:
            status = "ok"
            if window and t_now - window[0] >= SETTLE:
                closed[s["name"]] = iso(window[0])
        out.append({"name": s["name"], "tier": s["tier"], "status": status, "causes": causes,
                    "maintenance": maint_reason if status == "maintenance" else None,
                    "link": s.get("link"), "depends_on": s.get("depends_on"),
                    "probes": [{k: p.get(k) for k in ("id", "name", "status", "msg", "ping", "uptime_24h", "at")}
                               for p in prb],
                    "containers": [{k: c.get(k) for k in ("name", "state", "status", "health", "started_at",
                                                         "restarts", "cpu", "mem")} for c in mine]})

    by = {s["name"]: s for s in out}
    for s in out:
        dep = by.get(s["depends_on"])
        if s["causes"] and dep and dep["status"] in ("down", "degraded", "maintenance"):
            s["cause"] = "via " + dep["name"]
        else:
            s["cause"] = s["causes"][0] if s["causes"] else None
        if s["status"] != "ok":
            s["since"] = _since(state, "svc:" + s["name"] + ":" + s["status"], t_now)
    live = {"svc:%s:%s" % (s["name"], s["status"]) for s in out}
    for k in [k for k in state.get("since", {}) if k.startswith("svc:") and k not in live]:
        state["since"].pop(k)
    return out


def track_incidents(svcs, history, t_now, state):
    """Open an Incident after 5 min of real Down on a Critical Service, close it on recovery."""
    down_since = state.setdefault("down_since", {})
    for s in svcs:
        if s["tier"] != "critical":
            continue
        if s["status"] == "down":
            start = parse_time(down_since.setdefault(s["name"], iso(t_now)))
            if t_now - start >= INCIDENT_AFTER and not state.setdefault("open", {}).get(s["name"]):
                history.open_incident(s["name"], start.timestamp())
                state["open"][s["name"]] = True
        else:
            down_since.pop(s["name"], None)
            if state.setdefault("open", {}).pop(s["name"], None):
                history.close_incident(s["name"], t_now.timestamp())


def backfill_incidents(transitions, names, marks=()):
    """Rebuild past Incidents from Uptime Kuma's status changes: [(service, start, end), ...].

    transitions: [(monitor_id, status, time)] oldest first; names: {monitor_id: service};
    marks: times planned work started (reboots, updates): a Down within 2 h of one is Maintenance.
    """
    rows, down_at = [], {}
    for mid, status, t in transitions:
        if status == "down":
            down_at.setdefault(mid, t)
        elif status == "up" and mid in down_at:
            start = down_at.pop(mid)
            planned = any(m - dt.timedelta(minutes=10) <= start and t <= m + MAINTENANCE_MAX for m in marks)
            if t - start >= INCIDENT_AFTER and not planned:
                rows.append((names[mid], int(start.timestamp()), int(t.timestamp())))
    rows.sort(key=lambda r: r[1])
    merged = []
    for svc, a, b in rows:          # one Service seen by two probes = one Incident
        if merged and merged[-1][0] == svc and a <= merged[-1][2]:
            merged[-1] = (svc, merged[-1][1], max(b, merged[-1][2]))
        else:
            merged.append((svc, a, b))
    return merged


def counter(incidents, t_now, history_start):
    """Days without Incident, the record, and the last Incident."""
    if not incidents:
        days = (t_now - history_start).days
        return {"days": days, "record": days, "last": None}
    ongoing = any(i["end"] is None for i in incidents)
    ends = [i["end"] for i in incidents if i["end"] is not None]
    gaps = [(incidents[0]["start"] - history_start.timestamp()) / 86400]
    edge = None
    for i in sorted(incidents, key=lambda i: i["start"]):
        if edge is not None and i["start"] > edge:
            gaps.append((i["start"] - edge) / 86400)
        edge = max(edge or 0, i["end"] if i["end"] is not None else t_now.timestamp())
    days = 0 if ongoing else int((t_now.timestamp() - max(ends)) / 86400)
    last = max(incidents, key=lambda i: i["start"])
    return {"days": days, "record": max([days] + [int(g) for g in gaps]),
            "last": {"service": last["service"], "start": iso(parse_time(last["start"])),
                     "end": iso(parse_time(last["end"])) if last["end"] else None}}


def overall(svcs, other, t_now, state):
    """Problems (worst first) and the overall Status.

    other: [(key, level, title, cause, link[, since])] from the blocks (backups, disks, Hermes...);
    without a known start, "since" is when the collector first saw the Problem.
    """
    problems = []
    for s in svcs:
        if s["status"] != "ok":
            problems.append({"key": "svc:" + s["name"], "level": s["status"], "title": s["name"], "since": s["since"],
                             "cause": s["maintenance"] + (" · " + s["cause"] if s["cause"] else "")
                             if s["status"] == "maintenance" else s["cause"], "link": s["link"]})
    live = set()
    for key, level, title, cause, link, *known in other:
        live.add("p:" + key)
        since = _since(state, "p:" + key, t_now)
        problems.append({"key": key, "level": level, "title": title, "since": known[0] if known and known[0] else since,
                         "cause": cause, "link": link})
    for k in [k for k in state.get("since", {}) if k.startswith("p:") and k not in live]:
        state["since"].pop(k)
    problems.sort(key=lambda p: (-RANK[p["level"]], p["since"] or ""))
    level = max((p["level"] for p in problems), key=RANK.get, default="ok")
    word = {"ok": "All systems operational", "maintenance": "Maintenance",
            "degraded": "Degraded", "down": "Down"}[level]
    return {"status": level, "word": word, "problems": problems}
