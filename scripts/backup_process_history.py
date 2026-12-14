#!/usr/bin/env python3
"""Export bounded history windows and verify each backup directly on Google Drive."""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile

FORMAT = 'machine-telemetry-backup-v1'
CONFIG = Path('/etc/machine-telemetry/process-backup.json')
SOURCES = {'process': 'http://127.0.0.1:8429', 'machine': 'http://127.0.0.1:8428'}
ARCHIVE_RE = re.compile(r'linux0__(\d{8}T\d{6}Z)__(\d{8}T\d{6}Z)__[a-f0-9]{12}\.zip')


def stamp(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def hashes(path):
    md5, sha256 = hashlib.md5(), hashlib.sha256()
    with Path(path).open('rb') as handle:
        while block := handle.read(1024 * 1024):
            md5.update(block)
            sha256.update(block)
    return {'md5': md5.hexdigest(), 'sha256': sha256.hexdigest()}


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix('.tmp')
    with temporary.open('w') as handle:
        json.dump(value, handle, indent=2)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    if path.name == 'status.json':
        os.chmod(path, 0o644)


def export_archive(path, start, end, config_hash, sources=SOURCES):
    manifest = {'format': FORMAT, 'host': 'linux0', 'start': start, 'end': end,
                'start_utc': stamp(start), 'end_utc': stamp(end), 'configuration_sha256': config_hash,
                'created_at': time.time(), 'files': {}}
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for label, base in sources.items():
            params = urllib.parse.urlencode({'match[]': '{host="linux0"}', 'start': start, 'end': end})
            digest = hashlib.sha256()
            size = 0
            filename = label + '.native'
            with urllib.request.urlopen(base + '/api/v1/export/native?' + params, timeout=30) as response, \
                    archive.open(filename, 'w') as target:
                while block := response.read(1024 * 1024):
                    size += len(block)
                    if size > 256 * 1024 * 1024:
                        raise RuntimeError('Export exceeds 256 MiB; reduce the backup window')
                    target.write(block)
                    digest.update(block)
            # A downtime window can legitimately contain no samples; preserve that gap.
            manifest['files'][filename] = {'bytes': size, 'sha256': digest.hexdigest(),
                                           'source': base, 'empty': size <= 16}
        archive.writestr('manifest.json', json.dumps(manifest, indent=2))
    return manifest


def rclone(config, *arguments):
    routing = []
    for key, flag in [('drive_id', '--drive-team-drive'), ('root_folder_id', '--drive-root-folder-id')]:
        if key in config:
            routing.extend([flag, config[key]])
    result = subprocess.run(['/usr/bin/rclone', '--config', config['rclone_config'],
        '--contimeout', '10s', '--timeout', '45s', '--retries', '2', '--low-level-retries', '2',
        '--buffer-size', '4Mi', '--drive-chunk-size', '8Mi', '--tpslimit', '4',
        *routing, *arguments], text=True, capture_output=True, timeout=100)
    if result.returncode:
        raise RuntimeError('rclone ' + arguments[0] + ' failed: ' + result.stderr[-2000:])
    return result.stdout


def upload_verified(config, path, relative, immutable=True):
    destination = config['remote'].rstrip('/') + '/' + relative
    digest = hashes(path)
    args = ['copyto', str(path), destination, '--checksum']
    if immutable:
        args.append('--immutable')
    rclone(config, *args)
    remote = json.loads(rclone(config, 'lsjson', destination, '--stat', '--hash'))
    if remote['Size'] != path.stat().st_size or remote.get('Hashes', {}).get('md5') != digest['md5']:
        raise RuntimeError('Remote checksum/size verification failed: ' + relative)
    return {'path': relative, 'bytes': path.stat().st_size, **digest}


def destination_folder(config):
    # `lsjson --stat remote:directory` synthesizes a root with no name or ID.
    # Listing its parent returns the real Google Drive directory entry and stable ID.
    parent, leaf = config['remote'].rstrip('/').rsplit('/', 1)
    entries = json.loads(rclone(config, 'lsjson', parent, '--dirs-only', '--max-depth', '1'))
    matches = [entry for entry in entries if entry.get('Name') == leaf and entry.get('IsDir')]
    if len(matches) != 1 or not matches[0].get('ID'):
        raise RuntimeError('Backup destination is missing, ambiguous or has no stable ID')
    return matches[0]


def config_bundle(config, state_dir):
    root = Path('/opt/machine-telemetry/backup-source')
    paths = sorted(path for path in root.rglob('*') if path.is_file())
    paths.append(Path('/usr/local/bin/victoria-metrics-prod'))
    fingerprint = hashlib.sha256()
    for path in paths:
        info = path.stat()
        fingerprint.update(f'{path}:{info.st_size}:{info.st_mtime_ns}\n'.encode())
    cache = state_dir / 'configuration-cache.json'
    archive_path = state_dir / 'configuration.zip'
    expected = fingerprint.hexdigest()
    previous = json.loads(cache.read_text()) if cache.exists() else {}
    if previous.get('fingerprint') != expected or not archive_path.exists():
        with zipfile.ZipFile(archive_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for path in paths:
                name = str(path.relative_to(root)) if path.is_relative_to(root) else 'runtime/victoria-metrics-prod'
                archive.write(path, name)
        digest = hashes(archive_path)['sha256']
        atomic_json(cache, {'fingerprint': expected, 'sha256': digest})
    else:
        digest = previous['sha256']
    verified = upload_verified(config, archive_path, 'configuration/' + digest + '.zip')
    return verified


def prune(config, confirmed_end):
    # Only this installation's dedicated chunks directory and exact filenames are eligible.
    cutoff = min(time.time() - config['retention_days'] * 86400, confirmed_end - 86400)
    rows = json.loads(rclone(config, 'lsjson', config['remote'] + '/chunks', '--files-only'))
    removed = 0
    for row in rows:
        match = ARCHIVE_RE.fullmatch(row['Name'])
        if match is None or row['Path'] != row['Name']:
            continue
        end = dt.datetime.strptime(match[2], '%Y%m%dT%H%M%SZ').replace(tzinfo=dt.timezone.utc).timestamp()
        if end < cutoff:
            # Drive trash, never purge. Unrelated files and directories are untouched.
            rclone(config, 'deletefile', config['remote'] + '/chunks/' + row['Name'], '--drive-use-trash=true')
            removed += 1
    return removed


def run_backup(config):
    state_dir = Path(config['state_directory'])
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / 'backup.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state_file = state_dir / 'status.json'
        state = json.loads(state_file.read_text()) if state_file.exists() else {}
        cursor = state.get('backed_up_until', config['history_start'])
        # Leave time for Telegraf's flush and the database's visibility delay.
        cutoff = (int(time.time()) // 300) * 300 - 60
        if cursor >= cutoff:
            print('No new complete backup window yet.', flush=True)
            return state
        try:
            # Recheck destination identity before every write, including retention cleanup.
            folder = destination_folder(config)
            if folder.get('ID') != config['destination_id'] or not folder.get('IsDir'):
                raise RuntimeError('Backup destination identity changed')
            configuration = config_bundle(config, state_dir)
            for _ in range(12):
                end = min(cursor + 3600, cutoff)
                start = max(config['history_start'], cursor - 60)
                if start < time.time() - 30 * 86400:
                    raise RuntimeError('Unbacked history is older than local retention; explicit gap review required')
                with tempfile.TemporaryDirectory(prefix='staging-', dir=state_dir) as staging:
                    archive = Path(staging) / 'history.zip'
                    manifest = export_archive(archive, start, end, configuration['sha256'])
                    digest = hashes(archive)['sha256']
                    name = f'linux0__{stamp(start)}__{stamp(end)}__{digest[:12]}.zip'
                    uploaded = upload_verified(config, archive, 'chunks/' + name)
                    completed = {'format': FORMAT, 'host': 'linux0', 'success': True,
                        'last_success': time.time(), 'backed_up_until': end, 'backed_up_until_utc': stamp(end),
                        'last_archive': uploaded, 'configuration': configuration,
                        'remote': config['remote'], 'destination_id': config['destination_id'],
                        'retention_days': config['retention_days'],
                        'last_prune_date': state.get('last_prune_date')}
                    latest = Path(staging) / 'latest.json'
                    atomic_json(latest, completed)
                    upload_verified(config, latest, 'latest.json', immutable=False)
                    # Advance only after the archive and its completion receipt are verified off-host.
                    atomic_json(state_file, completed)
                    state, cursor = completed, end
                    print('Verified on Google Drive:', name, uploaded['bytes'], 'bytes', flush=True)
                if cursor >= cutoff:
                    break
            today = dt.datetime.now(dt.timezone.utc).date().isoformat()
            if state.get('last_prune_date') != today:
                state['trashed_expired_archives'] = prune(config, cursor)
                state['last_prune_date'] = today
                atomic_json(state_file, state)
            return state
        except Exception as error:
            # Preserve the confirmed cursor on any upload, verification or cleanup failure.
            state.update(success=False, failed_at=time.time(), error=str(error))
            atomic_json(state_file, state)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=CONFIG)
    args = parser.parse_args()
    result = run_backup(json.loads(args.config.read_text()))
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
