"""Docker containers: state, uptime, restart count, CPU and memory (from cgroups)."""

import re
from pathlib import Path

from .host import _rate
from .util import docker, iso, parse_time


def _cgroup(cid):
    base = Path("/sys/fs/cgroup/system.slice/docker-%s.scope" % cid)
    try:
        usage = int(re.search(r"usage_usec (\d+)", (base / "cpu.stat").read_text()).group(1))
        mem = int((base / "memory.current").read_text())
    except (OSError, AttributeError):
        return None, None
    rate = _rate("ctr_cpu_" + cid, usage)
    return (round(rate / 1e4, 1) if rate is not None else None), mem     # µs/s -> % of one core


# Containers started by a tool with `docker run` and no --name get a random Docker name (e.g. great_chaum),
# a new one at each start: show what they are instead. Key = image without tag.
IMAGE_LABELS = {"ghcr.io/belluxx/sharp-search-mcp": "sharp-search (Hermes)"}


def _repo(image):
    image = image.split("@", 1)[0]
    head, _, tail = image.rpartition(":")
    return head if head and "/" not in tail else image


def containers():
    out = []
    for c in docker("/containers/json?all=1"):
        d = docker("/containers/%s/json" % c["Id"])
        st = d["State"]
        cpu, mem = _cgroup(c["Id"]) if st["Running"] else (None, None)
        ports = sorted({int(b["HostPort"]) for bs in (d["HostConfig"].get("PortBindings") or {}).values()
                        for b in bs or [] if b.get("HostPort")})
        out.append({
            "name": c["Names"][0].lstrip("/"), "label": IMAGE_LABELS.get(_repo(c.get("Image") or "")),
            "state": st["Status"], "status": c["Status"],
            "health": (st.get("Health") or {}).get("Status"), "exit_code": st.get("ExitCode"),
            "created": iso(parse_time(d["Created"])), "started_at": iso(parse_time(st.get("StartedAt"))),
            "restarts": d.get("RestartCount", 0), "cpu": cpu, "mem": mem, "ports": ports,
            "pelican": (c.get("Labels") or {}).get("Service") == "Pelican"
                       and (c.get("Labels") or {}).get("ContainerType") == "server_process",
        })
    return out


def failing(c):
    """Why a container counts as broken, or None. A Pelican server stopped on purpose is fine."""
    if c["state"] in ("restarting", "dead", "created"):
        return c["state"]
    if c["state"] == "exited":
        if c["pelican"] and c["exit_code"] in (0, 130, 137, 143):
            return None
        return "exited (%s)" % c["exit_code"]
    if c["health"] == "unhealthy":
        return "unhealthy"
    return None
