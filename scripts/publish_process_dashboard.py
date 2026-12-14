#!/usr/bin/env python3
"""Publish process history via the Grafana API; prompt locally, never save credentials."""
import argparse
import base64
import datetime
import getpass
import json
import os
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
UID = 'linux0-process-history'
FIELDS = ['uid', 'title', 'panels', 'templating', 'description', 'links']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:3000')
    parser.add_argument('--token-file', type=Path)
    args = parser.parse_args()
    candidate = json.loads((ROOT / 'dashboards/linux0-process-history.json').read_text())
    receipt_path = ROOT / 'deployment/process-history-grafana.json'
    previous = json.loads(receipt_path.read_text()) if receipt_path.exists() else None
    # Confirm installation before requesting credentials or changing Grafana.
    with urllib.request.urlopen('http://127.0.0.1:8429/health', timeout=5) as response:
        response.read()
    if args.token_file:
        auth = 'Bearer ' + args.token_file.read_text().strip()
    elif os.environ.get('GRAFANA_TOKEN'):
        auth = 'Bearer ' + os.environ['GRAFANA_TOKEN']
    else:
        username = input('Grafana username: ').strip()
        password = getpass.getpass('Grafana password (not saved): ')
        auth = 'Basic ' + base64.b64encode(f'{username}:{password}'.encode()).decode()

    def api(path, payload=None, missing_ok=False):
        request = urllib.request.Request(args.url.rstrip('/') + path,
                    data=json.dumps(payload).encode() if payload is not None else None,
                    headers={'Authorization': auth, 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404 and missing_ok:
                return None
            raise RuntimeError(f'Grafana HTTP {error.code}: {error.read().decode()}') from None

    current = api('/api/dashboards/uid/' + UID, missing_ok=True)
    if current and current['meta'].get('provisioned'):
        raise RuntimeError('Dashboard is provisioned; update its source instead.')
    changed = current is None or any(current['dashboard'].get(field) != candidate.get(field) for field in FIELDS)
    if current and changed:
        if not previous or previous['dashboard']['version'] != current['dashboard']['version']:
            raise RuntimeError('Existing dashboard differs from the reviewed version; export and review before replacing.')
    datasource = api('/api/datasources/uid/' + UID, missing_ok=True)
    if datasource:
        if datasource['type'] != 'prometheus' or datasource['url'].rstrip('/') != 'http://127.0.0.1:8429':
            raise RuntimeError('Refusing to replace an unrelated datasource with the same UID')
    else:
        api('/api/datasources', {'uid': UID, 'name': 'Linux0 process history (30 days)',
            'type': 'prometheus', 'access': 'proxy', 'url': 'http://127.0.0.1:8429',
            'isDefault': False, 'jsonData': {'timeInterval': '10s', 'httpMethod': 'POST',
                                           'prometheusType': 'Prometheus'}})
        datasource = api('/api/datasources/uid/' + UID)
    proxy = api('/api/datasources/proxy/uid/' + UID + '/api/v1/query?' + urllib.parse.urlencode({
        'query': 'proc_history_collector_recorded{host="linux0"}'}))
    if proxy.get('status') != 'success' or not proxy['data']['result']:
        raise RuntimeError('Grafana cannot query the process history datasource')
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    if changed:
        if current:
            (ROOT / 'deployment' / ('process-dashboard-before-' + stamp + '.json')).write_text(
                json.dumps(current, indent=2) + '\n')
            candidate.update(id=current['dashboard']['id'], version=current['dashboard']['version'])
        api('/api/dashboards/db', {'dashboard': candidate, 'overwrite': False,
            'folderUid': current['meta'].get('folderUid', '') if current else '',
            'message': 'Add Linux0 per-process memory, swap and I/O history'})
    readback = api('/api/dashboards/uid/' + UID)
    for field in FIELDS:
        if readback['dashboard'].get(field) != candidate.get(field):
            raise RuntimeError('Published dashboard differs on readback: ' + field)
    # Add a discoverable link while preserving the current live Computer dashboard.
    computer = api('/api/dashboards/uid/kslhk2w')
    link = {'title': 'Linux0 process history', 'type': 'link', 'url': '/d/linux0-process-history',
            'includeVars': False, 'keepTime': True, 'targetBlank': False}
    linked = any(item.get('url', '').startswith('/d/' + UID) for item in computer['dashboard'].get('links', []))
    if not linked:
        if computer['meta'].get('provisioned'):
            raise RuntimeError('Process dashboard published; Computer is provisioned and needs its link added at source.')
        (ROOT / 'deployment' / ('computer-before-process-link-' + stamp + '.json')).write_text(
            json.dumps(computer, indent=2) + '\n')
        computer['dashboard'].setdefault('links', []).append(link)
        api('/api/dashboards/db', {'dashboard': computer['dashboard'], 'overwrite': False,
            'folderUid': computer['meta'].get('folderUid', ''), 'message': 'Link Linux0 process history'})
    computer_readback = api('/api/dashboards/uid/kslhk2w')
    for field in FIELDS:
        if computer_readback['dashboard'].get(field) != computer['dashboard'].get(field):
            raise RuntimeError('Computer dashboard differs on readback: ' + field)
    receipt = {'published_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
               'dashboard': readback['dashboard'], 'meta': readback['meta'],
               'datasource': {key: datasource[key] for key in ['uid', 'name', 'type', 'url']},
               'proxy_query': proxy, 'computer_version': computer_readback['dashboard']['version']}
    receipt_path.write_text(json.dumps(receipt, indent=2) + '\n')
    print('Published, linked from Computer and verified:', args.url.rstrip('/') + readback['meta']['url'])
    print('Receipt:', receipt_path)


if __name__ == '__main__':
    main()
