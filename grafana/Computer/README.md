# Computer

Dashboards about the lab computers: how busy they are, and what limits them.

| Dashboard | Use it to see |
|---|---|
| [basic](basic.json) | **Start here.** CPU, memory, swap, disks, network and uptime of every machine (Linux and Windows), from Telegraf. Pick the machine at the top. |
| [linux0-zen5-counters](linux0-zen5-counters.json) | Why linux0 is slow: CPU pipeline stalls, L3 cache and DRAM bandwidth, from the Zen 5 hardware counters. |
| [linux2-zen5-counters](linux2-zen5-counters.json) | The same for linux2 (Ryzen 9 9950X3D2: two L3 caches, two memory controllers). |
| [linux0-process-history](linux0-process-history.json) | Memory, swap and disk I/O of each process on linux0, for debugging. **Stopped on December 14, 2026**: shows older data only. |

Names follow `<host>-<what>`. A machine has a `<host>-zen5-counters` dashboard only when the
`zen5-counters` service runs on it (AMD Zen 5 CPUs).

Instruments and the lab environment are in the other folders and dashboards on the Dashboards page.

## Changing these dashboards

The dashboards here come from the MachineTelemetry repository, `grafana/Computer/`, and are
written by `grafana/sync_computer.py push`. If you change one in Grafana, run
`sync_computer.py pull` so the repository keeps the change. The Zen 5 dashboards are generated
by `linux/zen5/build_dashboard.py`: change that script, not the dashboard.

<!-- Links name the dashboard files of this folder: Grafana opens the dashboard of a linked
file. Links that start with / are taken as paths in the repository and do not work here. -->
