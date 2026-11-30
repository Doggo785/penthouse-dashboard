"""Uptime Kuma's probes, read straight from its SQLite database in read-only mode."""

import sqlite3

from .util import iso, now, parse_time

STATUS = {0: "down", 1: "up", 2: "pending", 3: "maintenance"}


def _db(path):
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)


def probes(path):
    """Every active monitor with its latest heartbeat and its 24 h availability."""
    with _db(path) as c:
        mons = {r[0]: {"id": r[0], "name": r[1], "type": r[2], "interval": r[3]}
                for r in c.execute("select id, name, type, interval from monitor where active = 1")}
        for mid in mons:        # one indexed lookup per monitor: a global max(id) scans the whole table
            row = c.execute("select status, msg, time, ping from heartbeat where monitor_id = ? "
                            "order by time desc limit 1", (mid,)).fetchone()
            if row:
                status, msg, time, ping = row
                mons[mid].update(status=STATUS.get(status, "unknown"), msg=msg or "", at=iso(parse_time(time)), ping=ping)
        since = int(now().timestamp()) - 86400
        for mid, up, down in c.execute(
                "select monitor_id, sum(up), sum(down) from stat_hourly where timestamp >= ? "
                "group by monitor_id", (since,)):
            if mid in mons and (up or down):
                mons[mid]["uptime_24h"] = round(100 * up / (up + down), 2)
    for m in mons.values():
        m.setdefault("status", "unknown")
        t = parse_time(m.get("at"))
        # a probe silent for 3 intervals is not trusted (Kuma stopped, push not received...)
        if m["type"] != "push" and (not t or (now() - t).total_seconds() > 3 * max(m["interval"], 60)):
            m["status"] = "stale"
    return sorted(mons.values(), key=lambda m: m["id"])


def response_series(path, ids, bucket=900):
    """Average response time per 15 min over the last 24 h, per monitor id."""
    since = int(now().timestamp()) - 86400
    out = {i: {} for i in ids}
    if not ids:
        return out
    with _db(path) as c:
        q = ("select monitor_id, timestamp / ? * ?, avg(ping) from stat_minutely "
             "where timestamp >= ? and ping > 0 and monitor_id in (%s) group by 1, 2" % ",".join("?" * len(ids)))
        for mid, t, ping in c.execute(q, (bucket, bucket, since, *ids)):
            out[mid][t] = round(ping)
    return out


def transitions(path, ids):
    """Important heartbeats (status changes) of some monitors, oldest first: (id, status, time)."""
    if not ids:
        return []
    with _db(path) as c:
        q = ("select monitor_id, status, time from heartbeat where important = 1 and monitor_id in (%s) "
             "order by time" % ",".join("?" * len(ids)))
        return [(mid, STATUS.get(st, "unknown"), parse_time(t)) for mid, st, t in c.execute(q, ids)]
