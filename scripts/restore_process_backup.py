#!/usr/bin/env python3
"""Verify backup ZIP contents and restore process/machine history to explicit local endpoints."""
import argparse
import hashlib
import http.client
import json
from pathlib import Path
import urllib.parse
import urllib.request
import zipfile


def validate(path):
    with zipfile.ZipFile(path) as archive:
        if archive.getinfo('manifest.json').file_size > 1024 * 1024:
            raise ValueError('Oversized manifest')
        manifest = json.loads(archive.read('manifest.json'))
        if manifest.get('format') != 'machine-telemetry-backup-v1' or manifest.get('host') != 'linux0':
            raise ValueError('Not a Linux0 process history backup: ' + str(path))
        if set(manifest['files']) != {'process.native', 'machine.native'}:
            raise ValueError('Unexpected archive contents')
        for filename, expected in manifest['files'].items():
            info = archive.getinfo(filename)
            if info.file_size != expected['bytes'] or info.file_size > 256 * 1024 * 1024:
                raise ValueError('Invalid export size: ' + filename)
            digest = hashlib.sha256()
            with archive.open(filename) as handle:
                while block := handle.read(1024 * 1024):
                    digest.update(block)
            if digest.hexdigest() != expected['sha256']:
                raise ValueError('Checksum mismatch: ' + filename)
    return manifest


def local_url(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port or parsed.path or parsed.query:
        raise ValueError('Use an explicit http://127.0.0.1:PORT endpoint without a path')
    return parsed


def restore(paths, destinations):
    # Check every archive before modifying the destination databases.
    manifests = [(path, validate(path)) for path in paths]
    for url in destinations.values():
        local_url(url)
        with urllib.request.urlopen(url + '/health', timeout=10) as response:
            response.read()
    for path, manifest in sorted(manifests, key=lambda item: item[1]['end']):
        with zipfile.ZipFile(path) as archive:
            for label, url in destinations.items():
                filename = label + '.native'
                parsed = local_url(url)
                connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=60)
                try:
                    with archive.open(filename) as handle:
                        connection.request('POST', '/api/v1/import/native', body=handle,
                            headers={'Content-Type': 'application/octet-stream',
                                     'Content-Length': str(manifest['files'][filename]['bytes'])})
                        response = connection.getresponse()
                        body = response.read()
                        if response.status != 204:
                            raise RuntimeError(f'Import failed: HTTP {response.status}: {body[:500]!r}')
                finally:
                    connection.close()
        print('Restored:', path.name, manifest['start_utc'], 'through', manifest['end_utc'], flush=True)
    for url in destinations.values():
        # A one-time recovery flush makes imported samples visible before clearing stale query caches.
        for endpoint in ['/internal/force_flush', '/internal/resetRollupResultCache']:
            with urllib.request.urlopen(url + endpoint, timeout=60) as response:
                response.read()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archives', type=Path, nargs='+')
    parser.add_argument('--process-url', required=True)
    parser.add_argument('--machine-url', required=True)
    args = parser.parse_args()
    restore(args.archives, {'process': args.process_url, 'machine': args.machine_url})


if __name__ == '__main__':
    main()
