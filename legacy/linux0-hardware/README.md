# linux0 hardware counters, as installed on November 4, 2026

These are the files that installed the hardware counter collector on linux0
(`install_hardware_history.py`, run with sudo on linux0 only). The service
there (`machine-telemetry-hardware.service`, user telegraf) still runs from
the copies in `/opt/machine-telemetry` and `/etc/systemd/system`.

They are kept for reference and are no longer maintained. The paths inside
the scripts point to the old layout (`scripts/`, `config/`). For new
installations, and to reinstall linux0, use `linux/zen5/`; see
`linux/zen5/README.html`.
