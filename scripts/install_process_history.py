#!/usr/bin/env python3
"""Install isolated Linux0 process history services; leave the existing relay untouched."""
import datetime
import json
import os
from pathlib import Path
import pwd
import shutil
import socket
import subprocess
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
STATE = Path('/var/lib/machine-telemetry-process-history-install')
UNITS = ['victoriametrics-process-history.service', 'telegraf-process-history.service']


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def query(expression):
    url = 'http://127.0.0.1:8429/api/v1/query?' + urllib.parse.urlencode({'query': expression})
    with urllib.request.urlopen(url, timeout=10) as response:
        data = json.load(response)
    if data['status'] != 'success':
        raise RuntimeError(str(data))
    return data['data']['result']


def main():
    if socket.gethostname().lower() != 'laserlablinux0':
        raise RuntimeError('This installer is prepared for LaserLabLinux0 only')
    if os.geteuid() != 0:
        raise PermissionError('Run using sudo')
    for user in ['telegraf', 'victoriametrics']:
        pwd.getpwnam(user)
    for binary in ['/usr/bin/telegraf', '/usr/local/bin/victoria-metrics-prod']:
        if not os.access(binary, os.X_OK):
            raise RuntimeError('Missing existing executable: ' + binary)
    files = {ROOT / 'scripts/collect_processes.py': Path('/opt/machine-telemetry/collect_processes.py'),
             ROOT / 'config/process-history.conf': Path('/etc/machine-telemetry/process-history.conf')}
    files.update({ROOT / 'config' / unit: Path('/etc/systemd/system') / unit for unit in UNITS})
    marker = STATE / 'installation.json'
    if any(dest.exists() for dest in files.values()) and not marker.exists():
        raise RuntimeError('Refusing to overwrite an unmanaged process-history installation')
    if not marker.exists():
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 8429))
    # Verify unit syntax before modifying any service.
    run('systemd-analyze', 'verify', *(str(ROOT / 'config' / unit) for unit in UNITS))
    STATE.mkdir(parents=True, exist_ok=True, mode=0o755)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup = STATE / ('before-' + stamp)
    backup.mkdir(mode=0o700)
    previous = {}
    old_files = {}
    for unit in UNITS:
        previous[unit] = {
            'active': subprocess.run(['systemctl', 'is-active', '--quiet', unit]).returncode == 0,
            'enabled': subprocess.run(['systemctl', 'is-enabled', '--quiet', unit]).returncode == 0}
    for dest in files.values():
        old_files[dest] = dest.exists()
        if dest.exists():
            shutil.copy2(dest, backup / dest.name)
    try:
        for source, dest in files.items():
            dest.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            shutil.copyfile(source, dest)
            os.chmod(dest, 0o644)
            os.chown(dest, 0, 0)
            run('restorecon', str(dest))
        # Validate cross-user /proc access with the same service account and capabilities.
        check = run('systemd-run', '--quiet', '--wait', '--pipe', '--collect',
                    '--unit=process-history-preflight-' + stamp,
                    '-p', 'User=telegraf', '-p', 'NoNewPrivileges=true',
                    '-p', 'ProtectSystem=strict', '-p', 'ProtectHome=true',
                    '-p', 'AmbientCapabilities=CAP_SYS_PTRACE CAP_DAC_READ_SEARCH',
                    '-p', 'CapabilityBoundingSet=CAP_SYS_PTRACE CAP_DAC_READ_SEARCH',
                    '/usr/bin/python3', '/opt/machine-telemetry/collect_processes.py',
                    '--require-complete-io', capture_output=True, timeout=30)
        print('Cross-user process access verified:', check.stdout.splitlines()[-1], flush=True)
        check = run('/usr/bin/telegraf', '--config', '/etc/machine-telemetry/process-history.conf',
                    '--test', capture_output=True, timeout=30,
                    env={**os.environ, 'MACHINE_TELEMETRY_NAME': 'linux0'})
        if ' E! ' in check.stderr or 'proc_history,' not in check.stdout:
            raise RuntimeError('Telegraf validation failed: ' + check.stderr)
        run('systemctl', 'daemon-reload')
        for unit in UNITS:
            run('systemctl', 'enable', unit)
            run('systemctl', 'restart', unit)
        print('Services started. Waiting for the first complete sample (up to 60 seconds)...', flush=True)
        deadline = time.monotonic() + 60
        while True:
            try:
                coverage = query('proc_history_collector_recorded{host="linux0"}')
                missing = query('proc_history_collector_io_unreadable{host="linux0"} + '
                                'proc_history_collector_unreadable{host="linux0"}')
                if coverage and float(coverage[0]['value'][1]) > 0 and missing and float(missing[0]['value'][1]) == 0:
                    break
            except (OSError, ValueError):
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError('No complete process sample received within 60 seconds')
            time.sleep(2)
        for unit in UNITS:
            run('systemctl', 'is-active', '--quiet', unit)
        record = {'installed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  'hostname': socket.gethostname(), 'interval_seconds': 10, 'retention_days': 30,
                  'coverage': coverage, 'missing_io': missing, 'backup': str(backup), 'units': UNITS}
        marker.write_text(json.dumps(record, indent=2) + '\n')
        os.chmod(marker, 0o644)
    except Exception:
        for unit in reversed(UNITS):
            subprocess.run(['systemctl', 'stop', unit], check=False)
            if not previous[unit]['enabled']:
                subprocess.run(['systemctl', 'disable', unit], check=False)
        for dest, existed in old_files.items():
            if existed:
                shutil.copy2(backup / dest.name, dest)
            else:
                dest.unlink(missing_ok=True)
        subprocess.run(['systemctl', 'daemon-reload'], check=False)
        for unit in UNITS:
            if previous[unit]['active']:
                subprocess.run(['systemctl', 'start', unit], check=False)
        raise
    print('Process history installed and verified. Receipt:', marker)
    print('Recorded processes:', coverage[0]['value'][1], '; unreadable process I/O: 0')


if __name__ == '__main__':
    main()
