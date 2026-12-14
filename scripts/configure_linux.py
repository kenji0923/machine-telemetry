#!/usr/bin/env python3
"""Name local machine metrics without tagging metrics received by the relay."""
import argparse
import datetime
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib

MACHINE_INPUTS = {'cpu', 'disk', 'diskio', 'kernel', 'mem', 'processes',
                  'swap', 'system', 'net'}


def configure(text):
    """Preserve the existing collector, output and listener configuration."""
    original = tomllib.loads(text)
    if original['agent'].get('omit_hostname') is not True:
        raise ValueError('Expected a relay with omit_hostname=true; review before applying')
    parts = re.split(r'(?m)(?=^\[\[)', text)
    found = set()
    for i, part in enumerate(parts):
        match = re.match(r'\[\[inputs\.(\w+)\]\]', part)
        if not match or match[1] not in MACHINE_INPUTS:
            continue
        name = match[1]
        found.add(name)
        tag_header = f'[inputs.{name}.tags]'
        if tag_header in part:
            # Only edit a block previously written by this installer.
            managed = (tag_header + '\n  host = "${MACHINE_TELEMETRY_NAME}"'
                       '\n  os = "linux"')
            if managed not in part:
                raise ValueError(f'Existing custom tags for {name}; review before applying')
        else:
            parts[i] = (part.rstrip() + '\n\n' + tag_header
                        + '\n  host = "${MACHINE_TELEMETRY_NAME}"\n  os = "linux"\n\n')
    if 'net' not in found:
        parts.append('[[inputs.net]]\n'
                     '[inputs.net.tags]\n  host = "${MACHINE_TELEMETRY_NAME}"\n'
                     '  os = "linux"\n')
    result = ''.join(parts)
    parsed = tomllib.loads(result)
    assert parsed.get('outputs') == original.get('outputs')
    assert parsed['agent'] == original['agent']
    for name, values in original['inputs'].items():
        if name not in MACHINE_INPUTS:
            assert parsed['inputs'][name] == values
    return result


def set_name(text, name):
    assignment = f'MACHINE_TELEMETRY_NAME={name}'
    if re.search(r'(?m)^MACHINE_TELEMETRY_NAME=', text):
        return re.sub(r'(?m)^MACHINE_TELEMETRY_NAME=.*$', assignment, text)
    return text.rstrip() + '\n' + assignment + '\n'


def atomic_write(path, content):
    stat = path.stat()
    fd, temp = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(content)
        os.chmod(temp, stat.st_mode & 0o777)
        os.chown(temp, stat.st_uid, stat.st_gid)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--machine-name', required=True)
    parser.add_argument('--config', type=Path, default=Path('/etc/telegraf/telegraf.conf'))
    parser.add_argument('--environment', type=Path, default=Path('/etc/default/telegraf'))
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', args.machine_name):
        parser.error('Machine name must be 1–63 letters, digits, dots, underscores or hyphens')
    config = configure(args.config.read_text())
    env = set_name(args.environment.read_text(), args.machine_name)
    with tempfile.TemporaryDirectory(prefix='machine-telemetry-') as directory:
        candidate = Path(directory) / 'telegraf.conf'
        candidate.write_text(config)
        proc = subprocess.run(
            ['telegraf', '--config', str(candidate), '--input-filter',
             ':'.join(sorted(MACHINE_INPUTS)), '--test'],
            env={**os.environ, 'MACHINE_TELEMETRY_NAME': args.machine_name},
            capture_output=True, text=True, timeout=60)
        if proc.returncode or '[inputs.' in proc.stderr and ' E! ' in proc.stderr:
            raise RuntimeError(proc.stderr)
        lines = [line.removeprefix('> ') for line in proc.stdout.splitlines()]
        for measurement in ['cpu', 'mem', 'disk', 'diskio', 'net', 'system']:
            if not any(line.startswith(measurement + ',') and
                       f'host={args.machine_name}' in line for line in lines):
                raise RuntimeError(f'Missing named {measurement} metric in validation')
        print(f'Validated {len(lines)} metric lines with host={args.machine_name}')
    if not args.apply:
        print('Dry run only. Use sudo with --apply to install and restart Telegraf.')
        return
    if os.geteuid() != 0:
        raise PermissionError('--apply requires root')
    suffix = datetime.datetime.now().strftime('.machine-telemetry-%Y%m%d-%H%M%S-%f.bak')
    backups = []
    for path in [args.config, args.environment]:
        backup = Path(str(path) + suffix)
        shutil.copy2(path, backup)
        os.chmod(backup, 0o600)
        backups.append((path, backup))
    try:
        atomic_write(args.config, config)
        atomic_write(args.environment, env)
        subprocess.run(['restorecon', str(args.config), str(args.environment)], check=True)
        subprocess.run(['systemctl', 'restart', 'telegraf'], check=True)
        subprocess.run(['systemctl', 'is-active', '--quiet', 'telegraf'], check=True)
    except Exception:
        for path, backup in backups:
            atomic_write(path, backup.read_text())
        subprocess.run(['restorecon', str(args.config), str(args.environment)], check=False)
        subprocess.run(['systemctl', 'restart', 'telegraf'], check=False)
        raise
    print('Applied; backups:', ', '.join(str(backup) for _, backup in backups))


if __name__ == '__main__':
    main()
