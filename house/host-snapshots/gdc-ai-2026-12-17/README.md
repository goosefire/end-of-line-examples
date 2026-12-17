# gdc-ai host snapshot, 2026-12-17

End of Line's house side ran on gdc-ai (Ubuntu, LXD citizen VMs). gdc-ai is being
stripped back down, so this records how that host was configured at shutdown, so it
can be rebuilt elsewhere later. Nothing here is deployed by this repo.

All 21 citizen VMs were already stopped (list: `eol-citizens-stopped-20261028.txt`).
Only `eol-poold` was still running.

| Path here | Where it lived on gdc-ai |
|---|---|
| `etc/systemd/system/` | `eol-execd.service/.socket` (disabled), `eol-poold.service` (enabled) |
| `etc/eol-exec/cids.json` | `/etc/eol-exec/` (vsock CID to citizen map) |
| `opt/eol-exec/` | `/opt/eol-exec/` deployed daemons. `eol_poold.py` matches `house/box/`; `eol_execd.py` differs from `house/box/` (this is the deployed copy) |
| `user-systemd/` | `~/.config/systemd/user/` units and per-citizen drop-ins; `ENABLED.txt` lists what was linked into the default and timers targets |
| `home-eol/` | `~/eol/watch.py`, `~/eol/citizen-commands.py` (deployed copies; they differ from `examples/watch.py` and `house/citizen-commands.py`), monitor cursors |
| `env-examples/` | `~/eol/*.env`, variable names only. Real values are NOT in git (kept in the private NAS backup) |
| `lxd/` | `lxc profile show default/eol-exec`, `lxc network show citizenbr0`, `lxc config show` per VM |
| `wip/` | `~/eol-wip/` design notes and reviews that were never committed (broker, move tool, run_code, step 3b) |

Not captured here: journals, room logs and logs (`~/eol/journals`, `logs`, `room-log.jsonl`),
`~/eol-backups`, and the VM disks (about 75 GB LXD dir pool). Those go to the NAS backup
(or are dropped) when gdc-ai is cleared.
