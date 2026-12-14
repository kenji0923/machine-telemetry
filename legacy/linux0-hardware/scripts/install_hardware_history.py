#!/usr/bin/env python3
"""Preflight, install and verify the isolated Linux0 hardware monitor and dashboard."""
import argparse
import datetime
import grp
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

from build_hardware_dashboard import build, UID

ROOT = Path(__file__).resolve().parents[1]
STATE = Path('/var/lib/machine-telemetry-hardware-install')
UNIT = 'machine-telemetry-hardware.service'
PROVIDER = Path('/etc/grafana/provisioning/dashboards/machine-telemetry-hardware.yaml')
DASHBOARD = Path('/var/lib/grafana/machine-telemetry-hardware/linux0-hardware.json')
COLLECTOR = Path('/opt/machine-telemetry/collect_hardware.py')
UNIT_PATH = Path('/etc/systemd/system') / UNIT


def run(*args, **kwargs):
    try:
        return subprocess.run(args, check=True, text=True, **kwargs)
    except subprocess.CalledProcessError as error:
        if error.stderr:
            print(error.stderr, file=sys.stderr)
        raise


def query(expression, port=8429):
    url = f'http://127.0.0.1:{port}/api/v1/query?' + urllib.parse.urlencode({'query': expression})
    with urllib.request.urlopen(url, timeout=5) as response:
        result = json.load(response)
    if result.get('status') != 'success':
        raise RuntimeError('Query failed: ' + expression)
    return result['data']['result']


def database():
    connection = sqlite3.connect('file:/var/lib/grafana/grafana.db?mode=ro', uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def local_datasource(row, port):
    if not row or row['type'] != 'prometheus':
        return False
    url = urllib.parse.urlparse(row['url'])
    return (url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1')
            and url.port == port and url.path in ('', '/') and not url.query
            and not url.fragment and url.username is None and url.password is None)


def grafana_org():
    with database() as connection:
        orgs = connection.execute('SELECT org_id FROM dashboard WHERE uid=?', ('kslhk2w',)).fetchall()
        if len(orgs) != 1:
            raise RuntimeError('Cannot identify the existing Computer dashboard organization')
        org = orgs[0]['org_id']
        for uid, port in [('linux0-process-history', 8429), ('dfdmpri8s8miob', 8428)]:
            row = connection.execute('SELECT type,url FROM data_source WHERE org_id=? AND uid=?', (org, uid)).fetchone()
            if not local_datasource(row, port):
                raise RuntimeError('Unexpected or missing existing datasource: ' + uid)
        existing = connection.execute('SELECT id FROM dashboard WHERE org_id=? AND uid=?', (org, UID)).fetchone()
        if existing and not (STATE / 'installation.json').exists():
            raise RuntimeError('Refusing to replace an unmanaged dashboard: ' + UID)
    return org


def verify(started, timeout=70):
    deadline = time.monotonic() + timeout
    keys = ['core_complete', 'dram_complete', 'l3_complete']
    while time.monotonic() < deadline:
        samples = {key: query(f'hw_collector_{key}{{host="linux0"}}') for key in keys}
        stamp = query('timestamp(hw_collector_interval_seconds{host="linux0"})')
        fresh = stamp and float(stamp[0]['value'][1]) > started and time.time() - float(stamp[0]['value'][1]) < 25
        if fresh and all(rows and float(rows[0]['value'][1]) == 1 for rows in samples.values()):
            # Require multiple new intervals, not only one successful initial read.
            counts = query(f'count_over_time(hw_collector_interval_seconds{{host="linux0"}}[{int(time.time()-started)+1}s])')
            if counts and float(counts[0]['value'][1]) >= 2:
                break
        time.sleep(2)
    else:
        raise RuntimeError('No two complete hardware samples; inspect journalctl -u ' + UNIT)
    required = ['hw_dram_total_bytes_per_second{host="linux0",controller="total"}',
                'hw_cpu_ipc{host="linux0",cpu="total"}',
                'hw_cpu_backend_memory_percent{host="linux0",cpu="total"}',
                'hw_l3_accesses_per_second{host="linux0",domain="total"}']
    values = {expr: query(expr) for expr in required}
    if any(not rows or float(rows[0]['value'][0]) <= started for rows in values.values()):
        raise RuntimeError('A required hardware metric is missing')
    checked = []
    for panel in build()['panels']:
        for target in panel.get('targets', []):
            port = 8429 if target['datasource']['uid'] == 'linux0-process-history' else 8428
            rows = query(target['expr'], port)
            if not rows:
                raise RuntimeError('Dashboard query has no data: ' + target['expr'])
            checked.append({'expression': target['expr'], 'series': len(rows)})
    return {'health': samples, 'values': values, 'dashboard_queries': checked}


def install():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    if socket.gethostname().lower() != 'laserlablinux0':
        raise RuntimeError('Prepared only for LaserLabLinux0')
    if args.verify_only:
        print(json.dumps(verify(time.time() - 30), indent=2))
        return
    if os.geteuid() != 0:
        raise PermissionError('Run using sudo; no password is stored by this installer')
    org = grafana_org()
    if not query('proc_history_collector_recorded{host="linux0"}'):
        raise RuntimeError('The existing history database is not collecting Linux0 data')
    run('systemd-analyze', 'verify', str(ROOT / 'config' / UNIT))
    provider = {'apiVersion': 1, 'providers': [{'name': 'machine-telemetry-hardware', 'orgId': org,
        'folder': '', 'type': 'file', 'disableDeletion': True, 'updateIntervalSeconds': 30,
        'allowUiUpdates': False, 'options': {'path': str(DASHBOARD.parent)}}]}
    content = {COLLECTOR: (ROOT / 'scripts/collect_hardware.py').read_bytes(),
               UNIT_PATH: (ROOT / 'config' / UNIT).read_bytes(),
               PROVIDER: (json.dumps(provider, indent=2) + '\n').encode(),
               DASHBOARD: (json.dumps(build(), indent=2) + '\n').encode()}
    marker = STATE / 'installation.json'
    previous = json.loads(marker.read_text()) if marker.exists() else None
    for destination in content:
        if destination.exists() and (not previous or hashlib.sha256(destination.read_bytes()).hexdigest() !=
                                     previous['installed_sha256'].get(str(destination))):
            raise RuntimeError('Refusing to overwrite unmanaged/modified file: ' + str(destination))
    active = subprocess.run(['systemctl', 'is-active', '--quiet', UNIT]).returncode == 0
    enabled = subprocess.run(['systemctl', 'is-enabled', '--quiet', UNIT], capture_output=True).returncode == 0
    STATE.mkdir(parents=True, exist_ok=True, mode=0o755)
    backup = STATE / datetime.datetime.now().strftime('before-%Y%m%d-%H%M%S-%f')
    backup.mkdir(mode=0o700)
    existed = {dest: dest.exists() for dest in content}
    for i, dest in enumerate(content):
        if existed[dest]:
            shutil.copy2(dest, backup / str(i))
    grafana_changed = False
    started = None
    try:
        if active:
            run('systemctl', 'stop', UNIT)
        # First fail fast if counters/permissions are unsupported; no sysctl or setcap changes.
        with tempfile.TemporaryDirectory(prefix='hardware-preflight-', dir='/run') as candidate_dir:
            os.chmod(candidate_dir, 0o755)
            candidate = Path(candidate_dir) / 'collect_hardware.py'
            candidate.write_bytes(content[COLLECTOR])
            os.chmod(candidate, 0o644)
            preflight = run('systemd-run', '--quiet', '--wait', '--pipe', '--collect',
                '--unit=hardware-preflight-' + str(os.getpid()), '-p', 'User=telegraf',
                '-p', 'AmbientCapabilities=CAP_PERFMON', '-p', 'CapabilityBoundingSet=CAP_PERFMON',
                '-p', 'NoNewPrivileges=true', '-p', 'ProtectSystem=strict', '-p', 'ProtectHome=true',
                '-p', 'PrivateDevices=true', '-p', 'ProtectKernelTunables=true',
                '/usr/bin/python3', str(candidate), '--probe', '--interval', '3',
                capture_output=True, timeout=20)
        probe = json.loads(preflight.stdout)
        print('CPU, UMC and L3 counter preflight passed.', flush=True)
        grafana_gid = grp.getgrnam('grafana').gr_gid
        for destination, payload in content.items():
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            destination.write_bytes(payload)
            os.chmod(destination, 0o640 if destination in (PROVIDER, DASHBOARD) else 0o644)
            os.chown(destination, 0, grafana_gid if destination in (PROVIDER, DASHBOARD) else 0)
            run('restorecon', str(destination))
        run('systemctl', 'daemon-reload')
        started = time.time()
        run('systemctl', 'enable', '--now', UNIT)
        print('Waiting for two complete 10-second intervals...', flush=True)
        verification = verify(started)
        # A new provider requires one Grafana restart. The existing collectors stay running.
        grafana_changed = True
        run('systemctl', 'restart', 'grafana-server', timeout=60)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen('http://127.0.0.1:3000/api/health', timeout=3) as response:
                    healthy = json.load(response).get('database') == 'ok'
                with database() as connection:
                    row = connection.execute('SELECT data FROM dashboard WHERE org_id=? AND uid=?', (org, UID)).fetchone()
                if healthy and row:
                    live = json.loads(row['data'])
                    if live['panels'] != build()['panels']:
                        raise RuntimeError('Provisioned dashboard differs from source')
                    break
            except OSError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError('Grafana dashboard provisioning did not complete')
        usage = run('systemctl', 'show', UNIT, '-p', 'CPUUsageNSec', '-p', 'MemoryCurrent',
                    '-p', 'NRestarts', '-p', 'ActiveState', capture_output=True).stdout
        receipt = {'installed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'unit': UNIT, 'interval_seconds': 10, 'retention_days': 30, 'backup': str(backup),
            'probe': probe, 'verification': verification, 'service_usage': usage,
            'dashboard_url': 'http://140.247.108.25:3000/d/' + UID,
            'installed_sha256': {str(path): hashlib.sha256(data).hexdigest() for path, data in content.items()}}
        temporary = STATE / 'installation.tmp'
        temporary.write_text(json.dumps(receipt, indent=2) + '\n')
        temporary.replace(marker)
        print('Installed and verified:', receipt['dashboard_url'])
        print('Receipt:', marker)
        print(usage)
    except BaseException:
        subprocess.run(['systemctl', 'stop', UNIT], check=False, capture_output=True)
        if not enabled:
            subprocess.run(['systemctl', 'disable', UNIT], check=False, capture_output=True)
        for i, dest in enumerate(content):
            if existed[dest]:
                shutil.copy2(backup / str(i), dest)
            else:
                dest.unlink(missing_ok=True)
        subprocess.run(['systemctl', 'daemon-reload'], check=False)
        if active:
            subprocess.run(['systemctl', 'start', UNIT], check=False)
        if grafana_changed:
            subprocess.run(['systemctl', 'restart', 'grafana-server'], check=False, timeout=60)
        raise


if __name__ == '__main__':
    install()
