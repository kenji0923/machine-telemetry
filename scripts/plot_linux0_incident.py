#!/usr/bin/env python3
"""Plot persisted machine metrics and sysstat samples around the forced restart."""
import datetime as dt
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

os.environ.setdefault('MPLCONFIGDIR', '/tmp/machine-telemetry-matplotlib')
import matplotlib
matplotlib.use('Agg')
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1] / 'deployment/linux0-investigation'
TZ = ZoneInfo('America/New_York')


def history(name):
    data = json.loads((ROOT / (name + '.json')).read_text())['data']['result'][0]['values']
    return ([dt.datetime.fromtimestamp(float(t), TZ) for t, _ in data],
            [float(value) for _, value in data])


def main():
    plt.rcParams.update({'font.size': 10, 'axes.spines.top': False,
                         'axes.spines.right': False, 'lines.linewidth': 1.3})
    fig, axes = plt.subplots(2, 2, figsize=(13, 8))
    fig.suptitle('linux0: full swap followed by severe memory reclaim and disk I/O stalls',
                 fontsize=15, fontweight='bold')
    for ax, name, title, unit, color in [
        (axes[0, 0], 'swap_percent', 'Swap remained almost full from October 29', 'Swap used (%)', '#ad3b31'),
        (axes[0, 1], 'memory_available_gib', 'Available RAM declined over several days', 'Available RAM (GiB)', '#20648e')]:
        x, y = history(name)
        ax.plot(x, y, color=color)
        ax.set_title(title, loc='left', fontsize=11)
        ax.set_ylabel(unit)
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%b %d', tz=TZ))
        ax.xaxis.set_major_locator(mdates.DayLocator(interval=3, tz=TZ))
        ax.grid(alpha=.18)
        ax.set_ylim(bottom=0)
    axes[0, 0].set_ylim(0, 105)
    samples = json.loads((ROOT / 'sysstat-before-restart.json').read_text())['sysstat']['hosts'][0]['statistics']
    x = [dt.datetime.fromisoformat(s['timestamp']['date'] + 'T' + s['timestamp']['time']).replace(
        tzinfo=dt.timezone.utc).astimezone(TZ) for s in samples]
    read = [next(d['rkB'] for d in s['disk'] if d['disk-device'] == 'nvme0n1') / 1024**2 for s in samples]
    wait = [s['cpu-load'][0]['iowait'] for s in samples]
    blocked = [s['queue']['blocked'] for s in samples]
    ax = axes[1, 0]
    ax.plot(x, read, color='#8a4e9d', marker='o', markersize=3)
    ax.set_title('NVMe reads reached about 6 GiB/s', loc='left', fontsize=11)
    ax.set_ylabel('NVMe read throughput (GiB/s)')
    ax.set_ylim(0, 7)
    ax = axes[1, 1]
    ax.plot(x, wait, color='#ad3b31', marker='o', markersize=3, label='CPU I/O wait')
    ax.set_title('Most CPU time was spent waiting for I/O', loc='left', fontsize=11)
    ax.set_ylabel('CPU I/O wait (%)', color='#ad3b31')
    ax.set_ylim(0, 100)
    twin = ax.twinx()
    twin.spines['right'].set_visible(True)
    twin.plot(x, blocked, color='#526170', linestyle='--', marker='s', markersize=3)
    twin.set_ylabel('Blocked tasks (dashed)', color='#526170')
    twin.set_ylim(0, 400)
    restart = dt.datetime(2026, 11, 3, 11, 45, tzinfo=TZ)
    for ax in axes[1]:
        ax.axvline(restart, color='#333333', linestyle=':', linewidth=1)
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%H:%M', tz=TZ))
        ax.xaxis.set_major_locator(mdates.MinuteLocator(byminute=[0, 30]))
        ax.set_xlim(dt.datetime(2026, 11, 3, 9, tzinfo=TZ), restart + dt.timedelta(minutes=8))
        ax.set_xlabel('November 3, 2026 — Eastern time (EST)')
        ax.grid(alpha=.18)
    axes[1, 0].annotate('Manual restart\n~11:45', xy=(restart, 1), xytext=(-72, 0),
                        textcoords='offset points', fontsize=9)
    fig.subplots_adjust(left=.07, right=.93, top=.89, bottom=.14, wspace=.30, hspace=.42)
    fig.text(.01, .012, 'Sources: VictoriaMetrics (top, 5-minute samples); persisted sysstat (bottom, interval averages).\n'
             'Telegraf stopped delivering pre-restart samples at 11:01; sysstat continued until 11:43. No per-process history was recorded.',
             fontsize=9, color='#526170')
    fig.savefig(ROOT / 'linux0-incident.png', dpi=150)
    print(ROOT / 'linux0-incident.png')


if __name__ == '__main__':
    main()
