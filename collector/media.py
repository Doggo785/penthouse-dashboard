"""Dogflix side: Requests (Jellyseerr, Sonarr, Radarr), now playing, calendar, qBittorrent.

A Request is anything awaited on Dogflix. States, in display order:
Stuck > Downloading > Searching > Not Released (see the project glossary).
"""

import datetime as dt
import json
import re
import sqlite3
from pathlib import Path

from .util import age_s, http_json, iso, now, parse_time

STUCK_AFTER = 3600            # a stall or a blocked import becomes Stuck after 1 h
NOT_FOUND_AFTER = 86400       # nothing found 24 h after release -> Stuck
CINEMA_TO_HOME = dt.timedelta(days=90)   # Radarr's own guess for a cinema-only date
ORDER = {"Stuck": 0, "Downloading": 1, "Searching": 2, "Not Released": 3}

SONARR, RADARR, SEERR, QBIT, JELLYFIN = (
    "http://127.0.0.1:8989", "http://127.0.0.1:7878", "http://127.0.0.1:5055",
    "http://127.0.0.1:8085", "http://127.0.0.1:8096")


class Keys:
    def __init__(self, media_dir):
        self.dir = Path(media_dir)
        self._cache = {}

    def get(self, app):
        if app not in self._cache:
            if app in ("sonarr", "radarr"):
                txt = (self.dir / app / "config.xml").read_text()
                self._cache[app] = re.search(r"<ApiKey>([^<]+)", txt).group(1)
            elif app == "seerr":
                self._cache[app] = json.loads((self.dir / "jellyseerr/settings.json").read_text())["main"]["apiKey"]
            elif app == "jellyfin":
                db = self.dir / "jellyfin/data/jellyfin.db"
                with sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=5) as c:
                    self._cache[app] = c.execute("select AccessToken from ApiKeys limit 1").fetchone()[0]
        return self._cache[app]

    def arr(self, app):
        return {"X-Api-Key": self.get(app)}

    def jf(self):
        return {"Authorization": 'MediaBrowser Token="%s"' % self.get("jellyfin")}


def _ep(season, numbers):
    numbers = sorted(set(numbers))
    if len(numbers) == 1:
        return "S%02dE%02d" % (season, numbers[0])
    if numbers == list(range(numbers[0], numbers[-1] + 1)):
        return "S%02dE%02d–E%02d" % (season, numbers[0], numbers[-1])
    return "S%02dE%02d +%d" % (season, numbers[0], len(numbers) - 1)


def _episodes_label(eps):
    by_season = {}
    for s, e in eps:
        by_season.setdefault(s, []).append(e)
    return " · ".join(_ep(s, n) for s, n in sorted(by_season.items()))


def _timeleft(text):
    """Sonarr/Radarr "d.hh:mm:ss" -> seconds."""
    if not text:
        return None
    m = re.match(r"(?:(\d+)\.)?(\d+):(\d+):(\d+)", text)
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def _busy(base, headers):
    """Series/movies Sonarr or Radarr is searching right now ("*" = a global missing search)."""
    ids = set()
    for c in http_json(base + "/api/v3/command", headers):
        if c.get("status") in ("queued", "started"):
            b = c.get("body") or {}
            if b.get("seriesId"):
                ids.add(b["seriesId"])
            ids.update(b.get("movieIds") or [])
            if c.get("name") in ("MissingEpisodeSearch", "MissingMoviesSearch") and not b.get("seriesId"):
                ids.add("*")
    return ids


def _queue_state(records, tracker, t_now):
    """One queue download (several records for a season pack) -> (state, detail, since, percent, left)."""
    r = records[0]
    key = str(r.get("downloadId") or r["id"])
    st = r.get("trackedDownloadState")
    err = (r.get("errorMessage") or "").lower()
    msgs = [m for s in r.get("statusMessages") or [] for m in s.get("messages") or []]
    size = sum(x.get("size") or 0 for x in records)
    left = sum(x.get("sizeleft") or 0 for x in records)
    pct = round(100 * (size - left) / size) if size else None
    problem = None
    if st == "importBlocked" or (st == "importPending" and r.get("trackedDownloadStatus") == "warning"):
        problem = "import blocked" + (": " + msgs[0] if msgs else "")
    elif st == "failedPending":
        problem = "download failed"
    elif "stalled" in err or (r.get("status") == "warning" and st == "downloading"):
        problem = "stalled, 0 sources"
    if problem:
        since = tracker.setdefault(key, iso(t_now))
        if (t_now - parse_time(since)).total_seconds() >= STUCK_AFTER:
            return "Stuck", problem, since, pct, None
    else:
        tracker.pop(key, None)
    return "Downloading", None, None, pct, _timeleft(r.get("timeleft"))


def requests(keys, seerr_url, tracker):
    """All Requests, sorted. `tracker` (persisted) remembers when each download first went wrong."""
    t_now = now()
    sk, rk = keys.arr("sonarr"), keys.arr("radarr")
    seen_now = set()

    who_movie, who_tv = {}, {}
    seerr = http_json(SEERR + "/api/v1/request?take=500&sort=added&filter=all", keys.arr("seerr"))
    for r in seerr.get("results", []):
        m, name = r.get("media") or {}, (r.get("requestedBy") or {}).get("displayName")
        if r.get("type") == "movie" and m.get("tmdbId"):
            who_movie.setdefault(m["tmdbId"], set()).add(name)
        elif m.get("tvdbId"):
            who_tv.setdefault(m["tvdbId"], {"names": set(), "available": m.get("status") == 5})["names"].add(name)

    out = []

    def add(state, title, kind, tmdb, who, detail=None, since=None, date=None, pct=None, left=None):
        out.append({"state": state, "title": title, "kind": kind, "detail": detail, "since": since,
                    "date": date, "percent": pct, "left": left, "who": ", ".join(sorted(w for w in who if w)),
                    "link": "%s/%s/%s" % (seerr_url.rstrip("/"), kind, tmdb) if tmdb else None})

    # ---- series: queue, then aired episodes without a file
    series = {s["id"]: s for s in http_json(SONARR + "/api/v3/series", sk)}
    busy_series = _busy(SONARR, sk)
    q = http_json(SONARR + "/api/v3/queue?pageSize=500&includeEpisode=true&includeSeries=true", sk)
    groups, queued_eps = {}, set()
    for r in q.get("records", []):
        groups.setdefault(r.get("downloadId") or r["id"], []).append(r)
        queued_eps.add(r.get("episodeId"))
    for key, recs in groups.items():
        seen_now.add(str(key))
        s = series.get(recs[0].get("seriesId"), recs[0].get("series") or {})
        eps = [((x.get("episode") or {}).get("seasonNumber", 0), (x.get("episode") or {}).get("episodeNumber", 0))
               for x in recs]
        state, detail, since, pct, left = _queue_state(recs, tracker, t_now)
        add(state, "%s %s" % (s.get("title", "?"), _episodes_label(eps)), "tv", s.get("tmdbId"),
            (who_tv.get(s.get("tvdbId")) or {}).get("names", ()), detail, since, pct=pct, left=left)

    missing = http_json(SONARR + "/api/v3/wanted/missing?pageSize=2000&monitored=true", sk)
    per = {}
    for e in missing.get("records", []):
        aired = parse_time(e.get("airDateUtc"))
        if e["id"] in queued_eps or not aired or aired > t_now:
            continue
        s = series.get(e["seriesId"], {})
        searching = ("*" in busy_series or e["seriesId"] in busy_series
                     or (t_now - aired).total_seconds() < NOT_FOUND_AFTER
                     or (age_s(parse_time(s.get("added"))) or 1e9) < 300)
        state = "Searching" if searching else "Stuck"
        g = per.setdefault((e["seriesId"], state), {"eps": [], "first": aired})
        g["eps"].append((e["seasonNumber"], e["episodeNumber"]))
        g["first"] = min(g["first"], aired)
    for (sid, state), g in per.items():
        s = series.get(sid, {})
        add(state, "%s %s" % (s.get("title", "?"), _episodes_label(g["eps"])), "tv", s.get("tmdbId"),
            (who_tv.get(s.get("tvdbId")) or {}).get("names", ()),
            "not found 24 h after airing" if state == "Stuck" else None,
            iso(g["first"] + dt.timedelta(seconds=NOT_FOUND_AFTER)) if state == "Stuck" else None)
    # requested series with nothing aired yet
    listed = {k[0] for k in per} | {g[0].get("seriesId") for g in groups.values()}
    for s in series.values():
        req = who_tv.get(s.get("tvdbId"))
        if req and not req["available"] and s["id"] not in listed and s.get("nextAiring"):
            add("Not Released", s["title"], "tv", s.get("tmdbId"), req["names"], date=s["nextAiring"])

    # ---- movies
    busy_movies = _busy(RADARR, rk)
    q = http_json(RADARR + "/api/v3/queue?pageSize=500&includeMovie=true", rk)
    mgroups = {}
    for r in q.get("records", []):
        mgroups.setdefault(r.get("downloadId") or r["id"], []).append(r)
    queued_movies = set()
    for key, recs in mgroups.items():
        seen_now.add(str(key))
        m = recs[0].get("movie") or {}
        queued_movies.add(recs[0].get("movieId"))
        state, detail, since, pct, left = _queue_state(recs, tracker, t_now)
        add(state, "%s (%s)" % (m.get("title", "?"), m.get("year", "")), "movie", m.get("tmdbId"),
            who_movie.get(m.get("tmdbId"), ()), detail, since, pct=pct, left=left)
    for m in http_json(RADARR + "/api/v3/movie", rk):
        if not m.get("monitored") or m.get("hasFile") or m["id"] in queued_movies:
            continue
        title, who = "%s (%s)" % (m["title"], m.get("year", "")), who_movie.get(m.get("tmdbId"), ())
        home = [parse_time(m[k]) for k in ("digitalRelease", "physicalRelease") if m.get(k)]
        cinema = parse_time(m.get("inCinemas"))
        if home:
            release = min(home)
            if release > t_now:
                add("Not Released", title, "movie", m["tmdbId"], who, date=iso(release))
            elif ((t_now - release).total_seconds() >= NOT_FOUND_AFTER and "*" not in busy_movies
                  and m["id"] not in busy_movies and (age_s(parse_time(m.get("added"))) or 1e9) >= 300):
                add("Stuck", title, "movie", m["tmdbId"], who, "not found 24 h after release",
                    iso(release + dt.timedelta(seconds=NOT_FOUND_AFTER)), date=iso(release))
            else:
                add("Searching", title, "movie", m["tmdbId"], who, date=iso(release))
        elif cinema and cinema + CINEMA_TO_HOME > t_now:
            add("Not Released", title, "movie", m["tmdbId"], who, "cinema only, home release estimated",
                date=iso(cinema + CINEMA_TO_HOME))
        elif cinema:          # a cinema-only date is never "not found"
            add("Searching", title, "movie", m["tmdbId"], who, "cinema only")
        else:
            add("Not Released", title, "movie", m["tmdbId"], who, "no release date")

    for k in [k for k in tracker if k not in seen_now]:
        tracker.pop(k)       # download finished or removed

    def sort_key(r):
        if r["state"] == "Stuck":
            return (0, r["since"] or "")
        if r["state"] == "Downloading":
            return (1, -(r["percent"] or 0))
        return (ORDER[r["state"]], r["date"] or "9999")
    return sorted(out, key=sort_key)


def now_playing(keys):
    out = []
    for s in http_json(JELLYFIN + "/Sessions?activeWithinSeconds=960", keys.jf()):
        item = s.get("NowPlayingItem")
        if not item:
            continue
        if item.get("Type") == "Episode":
            what = "%s S%02dE%02d" % (item.get("SeriesName", "?"), item.get("ParentIndexNumber") or 0,
                                     item.get("IndexNumber") or 0)
        else:
            what = "%s (%s)" % (item.get("Name", "?"), item.get("ProductionYear", ""))
        ps, tr = s.get("PlayState") or {}, s.get("TranscodingInfo")
        run_ticks = item.get("RunTimeTicks") or 0
        transcoding = None
        if tr and not tr.get("IsVideoDirect", True):
            transcoding = "%s×%s" % (tr.get("Width") or "?", tr.get("Height") or "?")
        out.append({"who": s.get("UserName"), "what": what,
                    "device": " · ".join(x for x in (s.get("DeviceName"), s.get("Client")) if x),
                    "percent": round(100 * (ps.get("PositionTicks") or 0) / run_ticks) if run_ticks else None,
                    "paused": bool(ps.get("IsPaused")), "transcoding": transcoding,
                    "reasons": (tr or {}).get("TranscodeReasons") or []})
    return out


def recently_added(keys, limit=5):
    d = http_json(JELLYFIN + "/Items?Recursive=true&SortBy=DateCreated&SortOrder=Descending"
                  "&IncludeItemTypes=Movie,Episode&Limit=%d&Fields=DateCreated" % limit, keys.jf())
    out = []
    for i in d.get("Items", []):
        if i.get("Type") == "Episode":
            label = "%s S%02dE%02d" % (i.get("SeriesName", "?"), i.get("ParentIndexNumber") or 0, i.get("IndexNumber") or 0)
        else:
            label = "%s (%s)" % (i.get("Name"), i.get("ProductionYear", ""))
        out.append({"title": label, "at": i.get("DateCreated")})
    return out


def upcoming(keys, days=7):
    t0 = now()
    t1 = t0 + dt.timedelta(days=days)
    rng = "start=%s&end=%s" % (t0.strftime("%Y-%m-%dT%H:%M:%SZ"), t1.strftime("%Y-%m-%dT%H:%M:%SZ"))
    out = []
    for e in http_json(SONARR + "/api/v3/calendar?includeSeries=true&unmonitored=false&" + rng, keys.arr("sonarr")):
        out.append({"date": e.get("airDateUtc"), "title": "%s S%02dE%02d" % (
            (e.get("series") or {}).get("title", "?"), e.get("seasonNumber", 0), e.get("episodeNumber", 0))})
    for m in http_json(RADARR + "/api/v3/calendar?unmonitored=false&" + rng, keys.arr("radarr")):
        for k, label in (("digitalRelease", "digital"), ("physicalRelease", "disc"), ("inCinemas", "cinema")):
            t = parse_time(m.get(k))
            if t and t0 <= t <= t1:
                out.append({"date": iso(t), "title": "%s (%s)" % (m.get("title"), label)})
                break
    return sorted(out, key=lambda x: x["date"] or "")


def qbittorrent():
    info = http_json(QBIT + "/api/v2/transfer/info")
    active = http_json(QBIT + "/api/v2/torrents/info?filter=downloading")
    return {"down": info.get("dl_info_speed"), "up": info.get("up_info_speed"),
            "active": len(active), "connection": info.get("connection_status")}
