"""The rules the Dashboard promises: status levels, Maintenance, Incidents, day counter, Stuck."""

import datetime as dt
import unittest

from collector import media, status
from collector.__main__ import forecast
from collector.util import iso, parse_time

NOW = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.timezone.utc)
BOOT = NOW - dt.timedelta(days=7)


def probe(name, st, msg=""):
    return {"id": 1, "name": name, "status": st, "msg": msg, "type": "http"}


def ctr(name, created=BOOT, state="running", pelican=False, exit_code=0):
    return {"name": name, "state": state, "status": "", "health": None, "exit_code": exit_code,
            "created": iso(created), "started_at": iso(created), "restarts": 0, "cpu": None, "mem": None,
            "ports": [], "pelican": pelican}


CFG = [
    {"name": "Dogflix", "tier": "critical", "probes": ["Dogflix (public)"], "containers": ["^jellyfin$"]},
    {"name": "Budget", "tier": "critical", "probes": ["Budget"], "containers": ["^actual-"], "depends_on": "Coolify Proxy"},
    {"name": "Coolify Proxy", "tier": "critical", "probes": ["Proxy"], "containers": ["^coolify-proxy$"]},
    {"name": "Sonarr", "tier": "background", "probes": ["Sonarr"], "containers": ["^sonarr$"]},
    {"name": "gluetun", "tier": "background", "probes": [], "containers": ["^gluetun$"]},
    {"name": "Game servers", "tier": "critical", "probes": [], "containers": ["^mc-router$"], "pelican_servers": True},
]


def run(probes, ctrs, state=None, extra=None, manual=None, now=NOW):
    state = {} if state is None else state
    out = status.services(CFG, {p["name"]: p for p in probes}, ctrs, extra or {}, now, BOOT, manual, state)
    return {s["name"]: s for s in out}, state


ALL_UP = [probe("Dogflix (public)", "up"), probe("Budget", "up"), probe("Proxy", "up"), probe("Sonarr", "up")]
CTRS = [ctr("jellyfin"), ctr("actual-x"), ctr("coolify-proxy"), ctr("sonarr"), ctr("gluetun"), ctr("mc-router")]


def with_probe(name, st, msg=""):
    return [probe(p["name"], st, msg) if p["name"] == name else p for p in ALL_UP]


class Services(unittest.TestCase):
    def test_all_ok(self):
        s, _ = run(ALL_UP, CTRS)
        self.assertTrue(all(x["status"] == "ok" for x in s.values()))

    def test_user_side_wins_over_containers(self):
        # Jellyfin's container runs but the public address does not answer: Down (ADR 0002)
        s, _ = run(with_probe("Dogflix (public)", "down", "502"), CTRS)
        self.assertEqual(s["Dogflix"]["status"], "down")
        self.assertIn("502", s["Dogflix"]["cause"])

    def test_background_only_degrades(self):
        s, _ = run(with_probe("Sonarr", "down"), CTRS)
        self.assertEqual(s["Sonarr"]["status"], "degraded")

    def test_no_probe_falls_back_on_containers(self):
        s, _ = run(ALL_UP, [c if c["name"] != "gluetun" else ctr("gluetun", state="exited", exit_code=1) for c in CTRS])
        self.assertEqual(s["gluetun"]["status"], "degraded")

    def test_cause_via_proxy(self):
        probes = [probe(p["name"], "down") if p["name"] in ("Budget", "Proxy") else p for p in ALL_UP]
        s, _ = run(probes, CTRS)
        self.assertEqual(s["Budget"]["cause"], "via Coolify Proxy")

    def test_pelican_server_stopped_on_purpose_is_fine(self):
        stopped = ctr("374c479a", state="exited", pelican=True, exit_code=143)
        s, _ = run(ALL_UP, CTRS + [stopped])
        self.assertEqual(s["Game servers"]["status"], "ok")

    def test_crashed_game_server_is_down(self):
        s, _ = run(ALL_UP, CTRS, extra={"Game servers": ["Cobbleverse crashed"]})
        self.assertEqual(s["Game servers"]["status"], "down")

    def test_redeploy_is_maintenance_then_down_after_2h(self):
        fresh = [c if c["name"] != "actual-x" else ctr("actual-x", created=NOW - dt.timedelta(minutes=3)) for c in CTRS]
        s, _ = run(with_probe("Budget", "down"), fresh)
        self.assertEqual(s["Budget"]["status"], "maintenance")
        old = [c if c["name"] != "actual-x" else ctr("actual-x", created=NOW - dt.timedelta(hours=2, minutes=1)) for c in CTRS]
        s, _ = run(with_probe("Budget", "down"), old)
        self.assertEqual(s["Budget"]["status"], "down")

    def test_window_closes_once_service_recovers(self):
        fresh = [c if c["name"] != "actual-x" else ctr("actual-x", created=NOW - dt.timedelta(minutes=5)) for c in CTRS]
        _, state = run(ALL_UP, fresh)                       # back up after the deploy
        s, _ = run(with_probe("Budget", "down"), fresh, state, now=NOW + dt.timedelta(minutes=30))
        self.assertEqual(s["Budget"]["status"], "down")      # a later failure is real

    def test_manual_maintenance(self):
        s, _ = run(with_probe("Dogflix (public)", "down"), CTRS, manual={"reason": "disk swap"})
        self.assertEqual(s["Dogflix"]["status"], "maintenance")
        self.assertEqual(s["Dogflix"]["maintenance"], "disk swap")


class FakeHistory:
    def __init__(self):
        self.rows = []

    def open_incident(self, svc, start):
        self.rows.append([svc, start, None])

    def close_incident(self, svc, end):
        for r in self.rows:
            if r[0] == svc and r[2] is None:
                r[2] = end


class Incidents(unittest.TestCase):
    def test_opens_after_5_min_and_closes(self):
        h, state = FakeHistory(), {}
        down = [{"name": "Dogflix", "tier": "critical", "status": "down"}]
        status.track_incidents(down, h, NOW, state)
        status.track_incidents(down, h, NOW + dt.timedelta(minutes=4), state)
        self.assertEqual(h.rows, [])
        status.track_incidents(down, h, NOW + dt.timedelta(minutes=5), state)
        self.assertEqual(len(h.rows), 1)
        status.track_incidents([{"name": "Dogflix", "tier": "critical", "status": "ok"}], h, NOW + dt.timedelta(minutes=9), state)
        self.assertIsNotNone(h.rows[0][2])

    def test_maintenance_and_background_never_open_one(self):
        h, state = FakeHistory(), {}
        for minutes in (0, 10):
            status.track_incidents([{"name": "Budget", "tier": "critical", "status": "maintenance"},
                                    {"name": "Sonarr", "tier": "background", "status": "degraded"}],
                                   h, NOW + dt.timedelta(minutes=minutes), state)
        self.assertEqual(h.rows, [])

    def test_backfill_skips_blips_and_planned_work(self):
        t = lambda m: NOW + dt.timedelta(minutes=m)        # noqa: E731
        tr = [(1, "down", t(0)), (1, "up", t(3)),           # blip < 5 min
              (1, "down", t(60)), (1, "up", t(80)),         # real incident
              (1, "down", t(300)), (1, "up", t(330))]       # during a reboot
        rows = status.backfill_incidents(tr, {1: "Dogflix"}, marks=[t(295)])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], int(t(60).timestamp()))

    def test_counter(self):
        day = 86400
        start = NOW - dt.timedelta(days=40)
        inc = [{"service": "A", "start": start.timestamp() + 10 * day, "end": start.timestamp() + 10 * day + 600},
               {"service": "B", "start": start.timestamp() + 35 * day, "end": start.timestamp() + 35 * day + 600}]
        c = status.counter(inc, NOW, start)
        self.assertEqual(c["days"], 4)
        self.assertEqual(c["record"], 24)
        self.assertEqual(c["last"]["service"], "B")
        inc[1]["end"] = None
        self.assertEqual(status.counter(inc, NOW, start)["days"], 0)


class Overall(unittest.TestCase):
    def test_worst_level_wins_and_problems_come_first(self):
        s, state = run(with_probe("Sonarr", "down"), CTRS)
        ov = status.overall(list(s.values()), [("backup:offsite", "degraded", "Offsite backup", "52 h", None)], NOW, state)
        self.assertEqual(ov["status"], "degraded")
        self.assertEqual(len(ov["problems"]), 2)
        s, state = run(with_probe("Dogflix (public)", "down"), CTRS)
        ov = status.overall(list(s.values()), [], NOW, state)
        self.assertEqual((ov["status"], ov["problems"][0]["title"]), ("down", "Dogflix"))


class Media(unittest.TestCase):
    def test_stall_becomes_stuck_after_one_hour_from_the_real_stall(self):
        rec = [{"id": 1, "downloadId": "x", "status": "warning", "trackedDownloadState": "downloading",
                "errorMessage": "The download is stalled with no connections", "size": 100, "sizeleft": 40}]
        tracker = {}
        self.assertEqual(media._queue_state(rec, tracker, NOW)[0], "Downloading")
        self.assertEqual(media._queue_state(rec, tracker, NOW + dt.timedelta(minutes=59))[0], "Downloading")
        state, detail, since, pct, _ = media._queue_state(rec, tracker, NOW + dt.timedelta(hours=1))
        self.assertEqual((state, detail, since, pct), ("Stuck", "stalled, 0 sources", iso(NOW), 60))

    def test_episode_labels(self):
        self.assertEqual(media._episodes_label([(2, 7)]), "S02E07")
        self.assertEqual(media._episodes_label([(1, 1), (1, 2), (1, 3)]), "S01E01–E03")
        self.assertEqual(media._episodes_label([(1, 1), (1, 5)]), "S01E01 +1")


class Helpers(unittest.TestCase):
    def test_parse_time_keeps_the_offset_after_fractions(self):
        self.assertEqual(iso(parse_time("2026-11-30T07:43:03.691513+01:00")), "2026-11-30T06:43:03Z")
        self.assertEqual(iso(parse_time("2026-11-30 22:01:06.369")), "2026-11-30T22:01:06Z")
        self.assertEqual(iso(parse_time("2026-11-30T19:40:10.3286328Z")), "2026-11-30T19:40:10Z")
        self.assertIsNone(parse_time("0001-01-01T00:00:00Z"))

    def test_forecast(self):
        pts = [[d * 86400, 50 + d] for d in range(10)]
        self.assertEqual(forecast(pts)["days_to_full"], 41)
        self.assertIsNone(forecast([[0, 50], [86400, 50], [172800, 49]])["days_to_full"])
        self.assertIsNone(forecast(pts[:2]))


if __name__ == "__main__":
    unittest.main()
