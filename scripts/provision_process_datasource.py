#!/usr/bin/env python3
"""Provision only the process-history datasource, then restart and verify Grafana."""
import datetime
import grp
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import time
import urllib.request

UID = 'linux0-process-history'
NAME = 'Linux0 process history (30 days)'
DEST = Path('/etc/grafana/provisioning/datasources/machine-telemetry-process-history.yaml')
STATE = Path('/var/lib/machine-telemetry-process-history-install')


def database():
    connection = sqlite3.connect('file:/var/lib/grafana/grafana.db?mode=ro', uri=True, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def main():
    if os.geteuid() != 0 or socket.gethostname().lower() != 'laserlablinux0':
        raise RuntimeError('Run with sudo on LaserLabLinux0')
    with urllib.request.urlopen('http://127.0.0.1:8429/health', timeout=5) as response:
        response.read()
    with database() as connection:
        orgs = connection.execute('SELECT org_id FROM dashboard WHERE uid=?', ('kslhk2w',)).fetchall()
        if len(orgs) != 1:
            raise RuntimeError('Cannot uniquely identify the Computer dashboard organization')
        org = orgs[0]['org_id']
        existing = connection.execute('SELECT uid, name, type, url FROM data_source '
                                      'WHERE org_id=? AND (uid=? OR name=?)', (org, UID, NAME)).fetchall()
    for row in existing:
        if row['uid'] != UID or row['type'] != 'prometheus' or row['url'].rstrip('/') != 'http://127.0.0.1:8429':
            raise RuntimeError('Refusing to replace a different datasource')
    config = {'apiVersion': 1, 'datasources': [{'uid': UID, 'name': NAME, 'orgId': org,
        'type': 'prometheus', 'access': 'proxy', 'url': 'http://127.0.0.1:8429',
        'isDefault': False, 'version': 1, 'editable': False,
        'jsonData': {'timeInterval': '10s', 'httpMethod': 'POST', 'prometheusType': 'Prometheus'}}]}
    # JSON is valid YAML; this keeps the installer dependency-free.
    content = json.dumps(config, indent=2) + '\n'
    previous = DEST.read_text() if DEST.exists() else None
    if previous is not None and previous != content:
        raise RuntimeError('Provisioning file differs; review it before replacing')
    try:
        DEST.write_text(content)
        os.chmod(DEST, 0o640)
        os.chown(DEST, 0, grp.getgrnam('grafana').gr_gid)
        subprocess.run(['restorecon', str(DEST)], check=True)
        print('Registering the process-history datasource; restarting Grafana...', flush=True)
        subprocess.run(['systemctl', 'restart', 'grafana-server'], check=True, timeout=60)
        deadline = time.monotonic() + 45
        while True:
            try:
                with urllib.request.urlopen('http://127.0.0.1:3000/api/health', timeout=3) as response:
                    health = json.load(response)
                with database() as connection:
                    row = connection.execute('SELECT uid, name, type, url, org_id FROM data_source '
                                             'WHERE org_id=? AND uid=?', (org, UID)).fetchone()
                if health.get('database') == 'ok' and row and row['url'] == 'http://127.0.0.1:8429':
                    break
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError('Grafana datasource registration did not complete')
            time.sleep(1)
        receipt = {'provisioned_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                   'datasource': dict(row), 'health': health, 'file': str(DEST)}
        STATE.mkdir(parents=True, exist_ok=True)
        output = STATE / 'grafana-datasource.json'
        output.write_text(json.dumps(receipt, indent=2) + '\n')
        os.chmod(output, 0o644)
        print('Datasource registered and Grafana is healthy. Receipt:', output)
    except Exception:
        if previous is None:
            DEST.unlink(missing_ok=True)
        else:
            DEST.write_text(previous)
        subprocess.run(['systemctl', 'restart', 'grafana-server'], check=False, timeout=60)
        raise


if __name__ == '__main__':
    main()
