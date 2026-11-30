"""30-day metric history and the Incident log, in one SQLite file."""

import sqlite3
import time

KEEP_DAYS = 30


class History:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path), timeout=10)
        self.db.executescript("""
            create table if not exists samples (ts integer not null, key text not null, value real not null);
            create index if not exists samples_key_ts on samples (key, ts);
            create table if not exists incidents (service text not null, start integer not null, end integer);
        """)

    def add(self, values, ts=None):
        ts = int(ts or time.time())
        self.db.executemany("insert into samples values (?, ?, ?)",
                            [(ts, k, float(v)) for k, v in values.items() if v is not None])
        self.db.commit()

    def purge(self):
        self.db.execute("delete from samples where ts < ?", (int(time.time()) - KEEP_DAYS * 86400,))
        self.db.commit()

    def series(self, key, seconds=86400, bucket=300):
        """[[bucket start, average], ...] over the last `seconds`."""
        since = int(time.time()) - seconds
        return [[t, round(v, 2)] for t, v in self.db.execute(
            "select ts / ? * ?, avg(value) from samples where key = ? and ts >= ? group by 1 order by 1",
            (bucket, bucket, key, since))]

    def daily(self, key, days=KEEP_DAYS):
        """Last value of each local day, for slow-moving metrics like disk fill."""
        since = int(time.time()) - days * 86400
        return [[t, round(v, 3)] for t, v in self.db.execute(
            "select max(ts), value from samples where key = ? and ts >= ? "
            "group by date(ts, 'unixepoch', 'localtime') order by 1", (key, since))]

    # ---- incidents

    def incidents(self):
        return [{"service": s, "start": a, "end": b} for s, a, b in
                self.db.execute("select service, start, end from incidents order by start")]

    def open_incident(self, service, start):
        self.db.execute("insert into incidents values (?, ?, null)", (service, int(start)))
        self.db.commit()

    def close_incident(self, service, end):
        self.db.execute("update incidents set end = ? where service = ? and end is null", (int(end), service))
        self.db.commit()

    def has_incidents(self):
        return self.db.execute("select count(*) from incidents").fetchone()[0] > 0

    def import_incidents(self, rows):
        self.db.executemany("insert into incidents values (?, ?, ?)", rows)
        self.db.commit()
