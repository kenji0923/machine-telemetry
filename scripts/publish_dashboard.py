#!/usr/bin/env python3
"""Publish the reviewed dashboard through Grafana's API with version checks."""
import argparse
import base64
import datetime
import getpass
import json
import os
from pathlib import Path
import urllib.error
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:3000')
    parser.add_argument('--dashboard', type=Path,
                        default=Path(__file__).resolve().parents[1] / 'dashboards/computer-english.json')
    parser.add_argument('--token-file', type=Path)
    args = parser.parse_args()
    if args.token_file:
        auth = 'Bearer ' + args.token_file.read_text().strip()
    elif os.environ.get('GRAFANA_TOKEN'):
        auth = 'Bearer ' + os.environ['GRAFANA_TOKEN']
    else:
        username = input('Grafana username: ').strip()
        password = getpass.getpass('Grafana password (not saved): ')
        auth = 'Basic ' + base64.b64encode(f'{username}:{password}'.encode()).decode()

    def api(path, payload=None):
        request = urllib.request.Request(args.url.rstrip('/') + path,
                    data=json.dumps(payload).encode() if payload is not None else None,
                    headers={'Authorization': auth, 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f'Grafana HTTP {error.code}: {error.read().decode()}') from None

    candidate = json.loads(args.dashboard.read_text())
    current = api('/api/dashboards/uid/' + candidate['uid'])
    if current['dashboard']['version'] != candidate['version']:
        raise RuntimeError('Dashboard changed since export; export it again before publishing.')
    if current['meta'].get('provisioned'):
        raise RuntimeError('Dashboard is provisioned; update its original provisioning file instead.')
    backup = args.dashboard.parent.parent / 'deployment' / (
        'grafana-before-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '.json')
    backup.write_text(json.dumps(current, ensure_ascii=False, indent=2) + '\n')
    payload = {'dashboard': candidate, 'overwrite': False,
               'message': 'Use English labels and add Linux/Windows machine telemetry',
               'folderUid': current['meta'].get('folderUid', '')}
    result = api('/api/dashboards/db', payload)
    readback = api('/api/dashboards/uid/' + candidate['uid'])
    for field in ['uid', 'title', 'panels', 'templating', 'description']:
        if readback['dashboard'].get(field) != candidate.get(field):
            raise RuntimeError(f'Published but readback differs in {field}; inspect Grafana before retrying.')
    receipt = {'result': result, 'dashboard': readback['dashboard'], 'meta': readback['meta']}
    (backup.parent / 'grafana-publication.json').write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    print('Published and verified:', args.url.rstrip('/') + result['url'])
    print('Previous version saved to:', backup)


if __name__ == '__main__':
    main()
