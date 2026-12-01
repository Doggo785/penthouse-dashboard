# penthouse-dashboard

A read-only status page for a single-server homelab, built to answer **"is everything OK?" in three seconds**, then show the details: Services, media requests, server health, backups, updates, game servers, the AI agent, security and Tailscale, all on one 1080p screen.

- **Zero AI tokens, zero dependencies.** A Python collector (standard library only) reads Uptime Kuma's database, the Docker socket, `/proc`, `/sys`, smartd's logs, journald and a few local APIs, then writes `web/data/status.json` every 30 s and a 30-day SQLite history every minute.
- **No application server.** The page is plain HTML/CSS/JS reading those files. It cannot act on the server.
- **Tailnet only.** The page is served by `tailscale serve`; nothing is exposed to the internet.
- **Phone view.** Below 1100 px wide, each block folds to one line (LED + key figure) so the whole state fits on one phone screen; a block with an amber or red LED opens by itself, and a block opened or closed by hand stays so on that device until its LED changes. Charts answer to a finger, and the page can be added to the home screen.

## Status model

| Level | Meaning |
|---|---|
| **OK** | Everything people use answers normally. |
| **Degraded** | Something is wrong without blocking anyone: a background Service, a backup older than 48 h, a disk over 85 %, a hot CPU/GPU/disk, a security fix waiting, a failed agent task… |
| **Down** | A Critical Service does not answer *from the user's side* (its public address, not just its container). |
| **Maintenance** | A Down right after a reboot, a container recreated by a deploy, or a declared maintenance. It lasts at most 2 h; after that the Down is real. |

An **Incident** is an unplanned Down of a Critical Service lasting 5 minutes or more outside Maintenance. It resets the *days without incident* counter. On first start, past Incidents are rebuilt from Uptime Kuma's history, skipping reboots and planned updates.

A media **Request** is *Stuck* when its download has been stalled for an hour (measured from the real stall), its import is blocked for an hour, or nothing was found 24 h after its **release** (a film with only a cinema date is never "not found").

## Layout

```
collector/      the collector (python3 -m collector)
web/            the page (index.html, app.css, app.js, fonts)
statusdot/      srv-status: one JSON line for a desktop status indicator
deploy/         systemd unit, install.sh, deploy.sh, the maint command
tests/          rule tests (python3 -m unittest discover -s tests -t .)
```

## Setup on the server

Requirements: Python 3.11+, Docker, Uptime Kuma (SQLite), Tailscale, and the user running the collector in the `docker` and `systemd-journal` groups.

```sh
PENTHOUSE_HOST=user@server ./deploy/deploy.sh     # copies the code to ~/penthouse-dashboard
# on the server:
mkdir -p ~/.config/penthouse-dashboard
cp ~/penthouse-dashboard/config.example.json ~/.config/penthouse-dashboard/config.json   # then edit it
cd ~/penthouse-dashboard && python3 -m collector --once                            # one pass, prints a summary
sudo ./deploy/install.sh                                                           # systemd service + `maint`
tailscale serve --bg --http=80 ~/penthouse-dashboard/web                           # needs tailscale operator rights
```

The configuration (addresses, service list, probe names, paths) stays outside the repository. Later deploys need no sudo: the collector restarts itself when its code changes.

## Maintenance

```sh
maint on "disk swap" 1h     # Downs are shown as Maintenance, not Incidents
maint status
maint off
```

## Status indicator

`statusdot/srv-status http://server.your-tailnet.ts.net` prints `{"state": "...", "tip": "..."}`. It says `unknown` only when the desktop itself has no Tailscale or no internet, and `down` when the desktop is connected but the server does not answer.

## Fonts

iA Writer Mono S, © Information Architects Inc., based on IBM Plex, under the SIL Open Font License (`web/fonts/LICENSE.md`).
