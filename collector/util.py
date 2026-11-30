"""Small helpers shared by every source: HTTP, Docker socket, commands, time, files."""

import datetime as dt
import http.client
import json
import os
import re
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

TIMEOUT = 10
UTC = dt.timezone.utc


def now():
    return dt.datetime.now(UTC)


def local_now():
    return dt.datetime.now().astimezone()


def parse_time(value):
    """ISO string, Kuma "YYYY-MM-DD HH:MM:SS.mmm" (UTC) or epoch seconds -> aware datetime."""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value, UTC)
    text = str(value).strip().replace("Z", "+00:00")
    if text.startswith("0001-"):            # Docker/.NET "never"
        return None
    if "T" not in text:
        text = text.replace(" ", "T", 1)
    if "." in text:                         # Python < 3.11 only parses 6 fractional digits
        head, _, tail = text.partition(".")
        digits = re.match(r"\d*", tail).group(0)
        zone = tail[len(digits):]
        text = "%s.%s%s" % (head, digits[:6].ljust(6, "0"), zone)
    t = dt.datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def iso(t):
    return t.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z") if t else None


def age_s(t):
    return (now() - t).total_seconds() if t else None


def http_json(url, headers=None, timeout=TIMEOUT):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def http_text(url, headers=None, timeout=TIMEOUT):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=TIMEOUT)
        self.socket_path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(TIMEOUT)
        s.connect(self.socket_path)
        self.sock = s


def docker(path):
    """GET on the Docker Engine API through its Unix socket (doggo is in the docker group)."""
    c = _UnixConnection("/var/run/docker.sock")
    try:
        c.request("GET", path)
        r = c.getresponse()
        body = r.read()
    finally:
        c.close()
    if r.status != 200:
        raise RuntimeError("docker %s -> HTTP %d" % (path, r.status))
    return json.loads(body)


def run(cmd, timeout=30, check=True):
    env = dict(os.environ, LC_ALL="C", PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    if check and p.returncode != 0:
        raise RuntimeError("%s: %s" % (" ".join(cmd[:3]), (p.stderr or p.stdout).strip()[:200]))
    return p.stdout


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def write_json(path, data):
    """Atomic write: the page or the Status Dot never reads half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


class Every:
    """Runs a slow source at most once per `seconds`, keeps its last result and error."""

    def __init__(self):
        self.cache = {}

    def get(self, name, seconds, fn, errors):
        hit = self.cache.get(name)
        if hit and time.monotonic() - hit[0] < seconds:
            if hit[2]:
                errors.append({"source": name, "error": hit[2]})
            return hit[1]
        try:
            value, err = fn(), None
        except Exception as exc:            # noqa: BLE001 - one broken source must not stop the rest
            value = hit[1] if hit else None
            err = "%s: %s" % (type(exc).__name__, str(exc)[:200])
            errors.append({"source": name, "error": err})
        self.cache[name] = (time.monotonic(), value, err)
        return value
