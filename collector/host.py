"""The DogPenthouse machine itself: CPU, memory, temperatures, GPU, disks, network."""

import datetime as dt
import glob
import json
import os
import re
import time
from pathlib import Path

from .util import docker, run

_prev = {}       # previous counters, for rates


def _rate(key, value):
    """Per-second rate of a growing counter since the previous call (None on the first call)."""
    t = time.monotonic()
    old = _prev.get(key)
    _prev[key] = (t, value)
    if not old or value < old[1] or t <= old[0]:
        return None
    return (value - old[1]) / (t - old[0])


def cpu():
    fields = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
    idle, total = fields[3] + fields[4], sum(fields[:8])
    busy_rate, total_rate = _rate("cpu_busy", total - idle), _rate("cpu_total", total)
    load = Path("/proc/loadavg").read_text().split()[:3]
    pct = round(100 * busy_rate / total_rate, 1) if busy_rate is not None and total_rate else None
    return {"percent": pct, "load": [float(x) for x in load], "cores": os.cpu_count()}


def memory():
    m = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, v = line.split(":", 1)
        m[k] = int(v.split()[0]) * 1024
    used = m["MemTotal"] - m["MemAvailable"]
    return {"total": m["MemTotal"], "used": used, "percent": round(100 * used / m["MemTotal"], 1),
            "swap_total": m["SwapTotal"], "swap_used": m["SwapTotal"] - m["SwapFree"]}


def cpu_temp():
    for hw in glob.glob("/sys/class/hwmon/hwmon*"):
        if Path(hw, "name").read_text().strip() in ("k10temp", "coretemp", "zenpower"):
            return round(int(Path(hw, "temp1_input").read_text()) / 1000, 1)
    return None


def gpu():
    out = run(["nvidia-smi", "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,"
               "memory.total,encoder.stats.sessionCount", "--format=csv,noheader,nounits"], timeout=10)
    name, temp, load, used, total, enc = [x.strip() for x in out.splitlines()[0].split(",")]
    return {"name": name, "temp": float(temp), "percent": float(load), "vram_used": int(used) * 2**20,
            "vram_total": int(total) * 2**20, "encode_sessions": int(enc)}


def uptime():
    return float(Path("/proc/uptime").read_text().split()[0])


def _netdev(path):
    out = {}
    for line in Path(path).read_text().splitlines()[2:]:
        name, data = line.split(":", 1)
        f = data.split()
        out[name.strip()] = (int(f[0]), int(f[8]))
    return out


def network():
    """Host traffic on the default-route interface and VPN traffic on gluetun's tun0, in bit/s."""
    iface = next((l.split()[0] for l in Path("/proc/net/route").read_text().splitlines()[1:]
                  if l.split()[1] == "00000000"), None)
    rx, tx = _netdev("/proc/net/dev")[iface]
    res = {"iface": iface, "in": _rate("net_in", rx), "out": _rate("net_out", tx)}
    try:
        pid = docker("/containers/gluetun/json")["State"]["Pid"]
        vrx, vtx = _netdev("/proc/%d/net/dev" % pid)["tun0"]
        res["vpn_in"], res["vpn_out"] = _rate("vpn_in", vrx), _rate("vpn_out", vtx)
    except Exception:                       # noqa: BLE001 - VPN down shows elsewhere
        res["vpn_in"] = res["vpn_out"] = None
    for k in ("in", "out", "vpn_in", "vpn_out"):
        if res[k] is not None:
            res[k] = round(res[k] * 8)
    return res


def _attrlog(serial):
    """Last line smartd wrote for this disk (world-readable, every 30 min): {id: raw}, time."""
    files = [f for f in glob.glob("/var/lib/smartmontools/attrlog.*.csv") if serial and serial in f]
    if not files:
        return None, None
    with open(files[0], "rb") as fh:
        fh.seek(max(0, os.path.getsize(files[0]) - 4096))
        last = fh.read().decode("ascii", "replace").strip().splitlines()[-1]
    parts = [p.strip() for p in last.split("\t")]
    stamp = dt.datetime.strptime(parts[0].rstrip(";"), "%Y-%m-%d %H:%M:%S").astimezone()   # local time
    attrs = {}
    for p in parts[1:]:
        f = p.rstrip(";").split(";")
        if len(f) == 3 and f[0].isdigit():
            attrs[int(f[0])] = int(f[2])
    return attrs, stamp


def disks(mounts):
    """Fill, temperature and SMART counters for each configured mount point."""
    tree = json.loads(run(["lsblk", "-J", "-o", "NAME,SERIAL,MODEL,MOUNTPOINTS"]))["blockdevices"]
    disk_of = {}
    for d in tree:
        for part in [d] + d.get("children", []):
            for mp in part.get("mountpoints") or []:
                if mp:
                    disk_of[mp] = d
    out = []
    for m in mounts:
        st = os.statvfs(m["mount"])
        total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
        d = disk_of.get(m["mount"], {})
        attrs, stamp = _attrlog(d.get("serial"))
        temp = None
        if attrs:
            raw = attrs.get(194, attrs.get(190))
            temp = raw & 0xFF if raw is not None else None     # Seagate packs min/max in the high bytes
        bad = {k: attrs.get(k, 0) for k in (5, 197, 198)} if attrs else {}
        out.append({"name": m["name"], "mount": m["mount"], "device": d.get("name"),
                    "model": d.get("model"), "total": total, "free": free,
                    "percent": round(100 * (total - free) / total, 1) if total else None,
                    "temp": temp, "smart_at": stamp.isoformat() if stamp else None,
                    "reallocated": bad.get(5), "pending": bad.get(197), "uncorrectable": bad.get(198),
                    "bad_sectors": any(bad.values())})
    return out


def media_pool(pool):
    """mergerfs pool: space films can still use, i.e. each member disk's free space minus its reserve."""
    st = os.statvfs(pool["mount"])
    used = (st.f_blocks - st.f_bfree) * st.f_frsize
    branches = []
    for b in pool["branches"]:
        if not os.path.isdir(b["path"]):
            branches.append({"name": b["name"], "usable": None})
            continue
        s = os.statvfs(b["path"])
        branches.append({"name": b["name"], "usable": max(0, s.f_bavail * s.f_frsize - b["reserve_gb"] * 10**9)})
    usable = sum(x["usable"] or 0 for x in branches)
    return {"mount": pool["mount"], "used": used, "usable": usable,
            "percent": round(100 * used / (used + usable), 1) if used + usable else None, "branches": branches}


def nvidia_driver_ready():
    """False when the NVIDIA DKMS module is not built for the newest installed kernel."""
    kernels = sorted((p.split("vmlinuz-", 1)[1] for p in glob.glob("/boot/vmlinuz-*")),
                     key=lambda v: [int(x) if x.isdigit() else x for x in re.split(r"[.+-]", v)])
    if not kernels:
        return {"ok": True, "kernel": None}
    status = run(["dkms", "status"], check=False)
    newest = kernels[-1]
    ok = any(newest in l and "installed" in l for l in status.splitlines())
    return {"ok": ok, "kernel": newest}


def ssh_failures():
    out = run(["journalctl", "-u", "ssh", "--since", "-24h", "--no-pager", "-q", "-o", "cat"], timeout=30)
    return sum(1 for l in out.splitlines()
               if re.search(r"Failed password|Invalid user|authentication failure", l))


def past_maintenance(backup_dir):
    """Times when planned work started: each shutdown/boot and each "pre-maj" backup before updates."""
    marks = []
    for line in run(["journalctl", "--list-boots", "--no-pager"], check=False).splitlines():
        for stamp in re.findall(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", line):
            marks.append(dt.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").astimezone())
    for d in glob.glob(os.path.join(backup_dir, "pre-maj-*")):
        m = re.search(r"pre-maj-(\d{8})-(\d{4})", d)
        if m:
            marks.append(dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M").astimezone())
    return sorted(marks)
