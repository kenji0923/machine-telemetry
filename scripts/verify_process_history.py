#!/usr/bin/env python3
"""Validate queries, freshness, coverage and service limits for process history."""
import argparse
import datetime
import json
from pathlib import Path
import subprocess
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def api(base, path, params):
    with urllib.request.urlopen(base + path + '?' + urllib.parse.urlencode(params), timeout=30) as response:
        payload = json.load(response)
    if payload['status'] != 'success':
        raise RuntimeError(str(payload))
    return payload['data']


def verify(base='http://127.0.0.1:8429', complete=True, services=True):
    now = time.time()
    receipt = {'checked_at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'base': base}
    for field in ['recorded', 'unreadable', 'io_unreadable', 'duration_seconds']:
        rows = api(base, '/api/v1/query', {'query': f'proc_history_collector_{field}{{host="linux0"}}'})['result']
        if len(rows) != 1:
            raise RuntimeError('Missing collector measurement: ' + field)
        receipt[field] = float(rows[0]['value'][1])
    age = api(base, '/api/v1/query', {'query': 'lag(proc_history_collector_recorded{host="linux0"}[30d])'})['result']
    receipt['sample_age_seconds'] = float(age[0]['value'][1])
    if receipt['recorded'] < 1 or receipt['sample_age_seconds'] > 30:
        raise RuntimeError('No fresh process samples')
    if complete and (receipt['unreadable'] or receipt['io_unreadable']):
        raise RuntimeError('Incomplete process / I/O permissions')
    dashboard = json.loads((ROOT / 'dashboards/linux0-process-history.json').read_text())
    checks = []
    for panel in dashboard['panels']:
        for target in panel.get('targets', []):
            source = (base if target['datasource']['uid'] == 'linux0-process-history'
                      else 'http://127.0.0.1:8428')
            expression = target['expr'].replace('${user:regex}', '.*').replace('${program:regex}', '.*').replace(
                '${pid:regex}', '.*').replace('$__range', '1h').replace('$__rate_interval', '1m')
            params = {'query': expression}
            endpoint = '/api/v1/query'
            if not target['instant']:
                endpoint += '_range'
                params.update(start=now - 300, end=now, step=10)
            result = api(source, endpoint, params)['result']
            if not result:
                raise RuntimeError('Dashboard query returned no series: ' + panel['title'] + ': ' + expression)
            checks.append({'panel': panel['title'], 'series': len(result), 'query': expression})
    receipt['dashboard_queries'] = checks
    receipt['users'] = api(base, '/api/v1/label/user/values', {
        'match[]': 'proc_history_rss_bytes{host="linux0"}', 'start': now - 300, 'end': now})
    if services:
        receipt['services'] = {}
        for unit in ['victoriametrics-process-history', 'telegraf-process-history']:
            subprocess.run(['systemctl', 'is-active', '--quiet', unit], check=True)
            subprocess.run(['systemctl', 'is-enabled', '--quiet', unit], check=True)
            properties = subprocess.check_output(['systemctl', 'show', unit,
                '-p', 'MemoryCurrent', '-p', 'MemoryMax', '-p', 'CPUUsageNSec', '-p', 'NRestarts',
                '-p', 'ActiveEnterTimestamp', '-p', 'User'], text=True)
            receipt['services'][unit] = dict(row.split('=', 1) for row in properties.splitlines())
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='http://127.0.0.1:8429')
    parser.add_argument('--allow-incomplete-io', action='store_true')
    parser.add_argument('--no-services', action='store_true')
    args = parser.parse_args()
    receipt = verify(args.base, not args.allow_incomplete_io, not args.no_services)
    output = ROOT / 'deployment/process-history-verification.json'
    output.write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps({key: value for key, value in receipt.items() if key != 'dashboard_queries'}, indent=2))
    print('Verified', len(receipt['dashboard_queries']), 'dashboard queries. Receipt:', output)


if __name__ == '__main__':
    main()
