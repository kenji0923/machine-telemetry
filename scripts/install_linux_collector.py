#!/usr/bin/env python3
"""Install a standalone Telegraf RPM collector (Python 3.9+, systemd)."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
from urllib.parse import urlparse


def command(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument('--machine-name', required=True)
    parser.add_argument('--expected-hostname', required=True)
    parser.add_argument('--relay-url', default='http://192.168.1.5:8080/telegraf')
    args = parser.parse_args()
    if socket.gethostname().lower() != args.expected_hostname.lower():
        raise RuntimeError('Unexpected deployment target: ' + socket.gethostname())
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', args.machine_name):
        parser.error('Invalid machine name')
    if (urlparse(args.relay_url).scheme not in ('http', 'https') or
            any(c in args.relay_url for c in '"\\\r\n')):
        parser.error('Invalid relay URL')
    if os.geteuid() != 0:
        raise PermissionError('Run this installer using sudo')
    release = json.loads((args.source / 'release.json').read_text())
    package = args.source / release['filename']
    if hashlib.sha256(package.read_bytes()).hexdigest() != release['sha256']:
        raise RuntimeError('Telegraf RPM SHA-256 mismatch')
    template = (args.source / 'telegraf-linux.conf.in').read_text()
    config_text = template.replace('@MACHINE_NAME@', args.machine_name).replace('@RELAY_URL@', args.relay_url)
    config = Path('/etc/telegraf/telegraf.conf')
    state = Path('/var/lib/machine-telemetry')
    marker = state / 'installation.json'
    installed = subprocess.run(['rpm', '-q', 'telegraf'], capture_output=True).returncode == 0
    if (installed or config.exists()) and not marker.exists():
        raise RuntimeError('Refusing to overwrite an unmanaged Telegraf installation')
    if installed:
        version = command('rpm', '-q', '--qf', '%{VERSION}', 'telegraf', capture_output=True).stdout
        if version != release['version']:
            raise RuntimeError('Existing Telegraf version differs; review before upgrading')
    else:
        command('rpm', '--install', '--test', str(package))
        command('rpm', '--install', str(package))
    state.mkdir(mode=0o755, parents=True, exist_ok=True)
    record = {'hostname': socket.gethostname(), 'machine_name': args.machine_name,
              'version': release['version'], 'relay': args.relay_url, 'status': 'prepared'}
    marker.write_text(json.dumps(record, indent=2) + '\n')
    os.chmod(marker, 0o644)
    timestamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
    backup = state / ('telegraf-before-' + timestamp + '.conf')
    shutil.copy2(config, backup)
    os.chmod(backup, 0o600)
    was_active = subprocess.run(['systemctl', 'is-active', '--quiet', 'telegraf']).returncode == 0
    fd, candidate_name = tempfile.mkstemp(prefix='machine-telemetry-', suffix='.candidate', dir=config.parent)
    candidate = Path(candidate_name)
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(config_text)
        os.chmod(candidate, 0o644)
        command('restorecon', str(candidate))
        test = command('runuser', '-u', 'telegraf', '--', '/usr/bin/telegraf',
                       '--config', str(candidate), '--test', capture_output=True, timeout=60)
        lines = [line.removeprefix('> ') for line in test.stdout.splitlines()]
        if ' E! ' in test.stderr:
            raise RuntimeError(test.stderr)
        for name in ['cpu', 'mem', 'disk', 'diskio', 'net', 'swap', 'system', 'kernel', 'processes']:
            if not any(line.startswith(name + ',') and f'host={args.machine_name}' in line for line in lines):
                raise RuntimeError('Missing named metric: ' + name)
        print('Validated nine inputs as the telegraf service account', flush=True)
        os.replace(candidate, config)
        command('restorecon', str(config))
        command('systemctl', 'enable', 'telegraf')
        command('systemctl', 'restart', 'telegraf')
        command('systemctl', 'is-active', '--quiet', 'telegraf')
    except Exception:
        if candidate.exists():
            candidate.unlink()
        shutil.copyfile(backup, config)
        os.chmod(config, 0o644)
        command('restorecon', str(config))
        if was_active:
            subprocess.run(['systemctl', 'restart', 'telegraf'], check=False)
        elif not installed:
            subprocess.run(['systemctl', 'disable', '--now', 'telegraf'], check=False)
        raise
    record.update(status='running', configured_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  backup=str(backup))
    marker.write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps(record))


if __name__ == '__main__':
    main()
