#!/usr/bin/env python3
"""Install and verify scheduled, off-host process-history backups on Linux0."""
import configparser
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time

from backup_process_history import destination_folder, rclone, upload_verified

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_DRIVE = 'FAS PHYSICS FanGroup 2025'
EXPECTED_API_NAME = 'FAS/PHYSICS/FanGroup/2025'
REMOTE = 'GoogleDrive:Data/SchiffMoment/computer/2026-11-03_Linux0ProcessMonitor'
DEST = Path('/etc/machine-telemetry/process-backup.json')
STATE = Path('/var/lib/machine-telemetry-process-backup')
UNITS = ['process-history-backup.service', 'process-history-backup.timer']


def command(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def resolve_root(config, route):
    drives = json.loads(rclone(config, 'backend', 'drives', 'GoogleDrive:'))
    matches = [drive for drive in drives if drive['name'].strip() in (EXPECTED_DRIVE, EXPECTED_API_NAME)]
    if len(matches) == 1:
        return {'drive_id': matches[0]['id'], 'root_folder_id': matches[0]['id'],
                'root_kind': 'shared_drive', 'api_drive_name': matches[0]['name']}
    if matches:
        raise RuntimeError('Multiple shared drives have the requested name; refusing an ambiguous destination')
    # A shared My Drive folder has a folder ID, not a Shared Drive ID. Search exact names,
    # then pin that folder explicitly without modifying the existing rclone configuration.
    search_config = {**config, 'drive_id': '', 'root_folder_id': ''}
    query = f"name = '{EXPECTED_DRIVE}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    folders = json.loads(rclone(search_config, 'backend', 'query', 'GoogleDrive:', query)) or []
    matching_existing = [folder for folder in folders if folder['id'] == route.get('root_folder_id')]
    if len(matching_existing) == 1:
        folders = matching_existing
    if len(folders) != 1:
        diagnostic = {'configured_team_drive': route.get('team_drive'),
                      'configured_root_folder': route.get('root_folder_id'),
                      'matching_folders': [{'id': folder['id'], 'name': folder['name']} for folder in folders],
                      'shared_drive_names': [drive['name'] for drive in drives if 'Fan' in drive['name']]}
        target = ROOT / 'deployment/process-backup-destination-diagnostic.json'
        target.write_text(json.dumps(diagnostic, indent=2) + '\n')
        os.chmod(target, 0o644)
        raise RuntimeError('Cannot uniquely identify the requested root; safe routing diagnostics: ' + str(target))
    return {'drive_id': '', 'root_folder_id': folders[0]['id'], 'root_kind': 'shared_folder'}


def main():
    if os.geteuid() != 0 or socket.gethostname().lower() != 'laserlablinux0':
        raise RuntimeError('Run using sudo on LaserLabLinux0')
    command('systemd-analyze', 'verify', *(str(ROOT / 'config' / unit) for unit in UNITS))
    config = {'rclone_config': '/root/.config/rclone/rclone.conf', 'remote': REMOTE,
              'state_directory': str(STATE), 'retention_days': 35}
    print('Checking the shared drive and exact destination folder...', flush=True)
    # Inspect only routing identifiers. Credentials stay inside the existing root-owned config.
    routes = configparser.ConfigParser(interpolation=None)
    routes.read(config['rclone_config'])
    route = routes['GoogleDrive']
    if route.get('type') != 'drive':
        raise RuntimeError('Expected the existing GoogleDrive remote to use the drive backend')
    config.update(resolve_root(config, route))
    print('Verified named root:', EXPECTED_DRIVE, '(' + config['root_kind'] + ')', flush=True)
    folder = destination_folder(config)
    if not folder.get('IsDir') or folder.get('Name') != '2026-11-03_Linux0ProcessMonitor':
        raise RuntimeError('Requested destination directory was not found')
    config['destination_id'] = folder['ID']
    receipt = json.loads(Path('/var/lib/machine-telemetry-process-history-install/installation.json').read_text())
    started = dt.datetime.fromisoformat(receipt['installed_at']).timestamp()
    config['history_start'] = int(started // 60) * 60 - 60
    config['drive_name'] = EXPECTED_DRIVE
    if DEST.exists():
        old = json.loads(DEST.read_text())
        if old['remote'] != REMOTE or old['destination_id'] != config['destination_id']:
            raise RuntimeError('Existing backup points to another destination; refusing to replace it')
        config['history_start'] = old['history_start']
    elif any((Path('/etc/systemd/system') / unit).exists() for unit in UNITS):
        raise RuntimeError('Refusing to overwrite an unmanaged backup service')
    STATE.mkdir(parents=True, exist_ok=True, mode=0o755)
    os.chmod(STATE, 0o755)
    backup = STATE / ('installation-before-' + dt.datetime.now().strftime('%Y%m%d-%H%M%S'))
    backup.mkdir(mode=0o700)
    for path in [DEST, *(Path('/etc/systemd/system') / unit for unit in UNITS)]:
        if path.exists():
            shutil.copy2(path, backup / path.name)
    subprocess.run(['systemctl', 'stop', 'process-history-backup.timer'], check=False, capture_output=True)
    if DEST.exists():
        command('systemctl', 'stop', 'process-history-backup.service')
    DEST.parent.mkdir(parents=True, exist_ok=True)
    DEST.write_text(json.dumps(config, indent=2) + '\n')
    os.chmod(DEST, 0o644)
    program = Path('/opt/machine-telemetry/backup_process_history.py')
    shutil.copyfile(ROOT / 'scripts/backup_process_history.py', program)
    os.chmod(program, 0o644)
    # Explicit allowlist: no credentials, Grafana DB, rclone config or unrelated lab data.
    bundle = Path('/opt/machine-telemetry/backup-source')
    sources = [ROOT / 'docs/process-backup-restore.html', ROOT / 'dashboards/linux0-process-history.json']
    sources.extend(ROOT / 'scripts' / name for name in [
        'collect_processes.py', 'backup_process_history.py', 'restore_process_backup.py',
        'replay_process_history.py', 'install_process_history.py', 'install_process_backup.py',
        'publish_process_dashboard.py', 'provision_process_datasource.py', 'verify_process_history.py'])
    sources.extend(ROOT / 'config' / name for name in [
        'process-history.conf', 'telegraf-process-history.service', 'victoriametrics-process-history.service',
        'process-history-backup.service', 'process-history-backup.timer'])
    for source in sources:
        target = bundle / source.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        os.chmod(target, 0o644)
    for source, target_name in [
        ('/etc/machine-telemetry/process-history.conf', 'config/process-history.conf'),
        ('/etc/systemd/system/telegraf-process-history.service', 'config/telegraf-process-history.service'),
        ('/etc/systemd/system/victoriametrics-process-history.service', 'config/victoriametrics-process-history.service'),
        ('/opt/machine-telemetry/collect_processes.py', 'scripts/collect_processes.py')]:
        shutil.copyfile(source, bundle / target_name)
    version = command('/usr/local/bin/victoria-metrics-prod', '-version', capture_output=True).stdout.strip()
    (bundle / 'runtime').mkdir(exist_ok=True)
    (bundle / 'runtime/version.txt').write_text(version + '\n')
    for unit in UNITS:
        shutil.copyfile(ROOT / 'config' / unit, Path('/etc/systemd/system') / unit)
    command('restorecon', '-R', '/opt/machine-telemetry', str(DEST),
            *(str(Path('/etc/systemd/system') / unit) for unit in UNITS))
    upload_verified(config, ROOT / 'docs/process-backup-restore.html', 'Recovery.html', immutable=False)
    command('systemctl', 'daemon-reload')
    print('Running the first backup and cloud checksum verification (up to four minutes)...', flush=True)
    command('systemctl', 'start', '--no-block', 'process-history-backup.service')
    deadline = time.monotonic() + 260
    last_notice = time.monotonic()
    while True:
        result = command('systemctl', 'show', 'process-history-backup.service',
                         '-p', 'ActiveState', '-p', 'Result', capture_output=True).stdout
        status = dict(row.split('=', 1) for row in result.splitlines())
        if status['ActiveState'] in ('failed', 'inactive'):
            if status.get('Result') != 'success':
                raise RuntimeError('First backup failed; timer remains disabled. '
                                   'Inspect journalctl -u process-history-backup.service')
            break
        if time.monotonic() >= deadline:
            raise RuntimeError('First backup did not finish before the installation deadline')
        if time.monotonic() - last_notice >= 15:
            print('Backup is still running; waiting for verified cloud receipt...', flush=True)
            last_notice = time.monotonic()
        time.sleep(2)
    result = json.loads((STATE / 'status.json').read_text())
    if not result.get('success') or time.time() - result.get('last_success', 0) > 300:
        raise RuntimeError('Missing fresh, verified backup receipt; timer remains disabled')
    command('systemctl', 'enable', '--now', 'process-history-backup.timer')
    command('systemctl', 'is-active', '--quiet', 'process-history-backup.timer')
    print('Backup verified and five-minute timer enabled.')
    print('Drive:', EXPECTED_DRIVE)
    print('Folder:', 'https://drive.google.com/drive/folders/' + folder['ID'])
    print('Verified through:', result['backed_up_until_utc'])
    print('Receipt:', STATE / 'status.json')


if __name__ == '__main__':
    main()
