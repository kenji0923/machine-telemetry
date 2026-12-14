#!/usr/bin/env python3
"""Check service state, shared metric coverage and freshness after deployment."""
import concurrent.futures
import datetime
import json
from pathlib import Path
import subprocess
import urllib.parse
import urllib.request
from windows_remote import run

ROOT = Path(__file__).resolve().parents[1]
LINUX_HOSTS = ['linux0', 'linux1']
WINDOWS_HOSTS = ['gen0', 'gen1', 'micro0', 'micro1']
HOSTS = LINUX_HOSTS + WINDOWS_HOSTS


def query(expr):
    url = 'http://localhost:8428/api/v1/query?' + urllib.parse.urlencode({'query': expr})
    with urllib.request.urlopen(url, timeout=20) as response:
        value = json.load(response)
    if value['status'] != 'success':
        raise RuntimeError(value)
    return value['data']['result']


def check_windows(host):
    script = r'''$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
$svc=Get-CimInstance Win32_Service -Filter "Name='telegraf'"
$log=@(Get-Content 'C:\ProgramData\MachineTelemetry\telegraf.log' -Tail 100 | ForEach-Object {$_.ToString()})
$start=0; for($i=0;$i -lt $log.Count;$i++){if($log[$i] -match 'Starting Telegraf'){$start=$i}}
$recent=@($log[$start..($log.Count-1)])
$config=[IO.File]::ReadAllText('C:\Program Files\MachineTelemetry\telegraf.conf')
[pscustomobject]@{Hostname=$env:COMPUTERNAME;State=$svc.State;StartMode=$svc.StartMode;Path=$svc.PathName;Errors=@($recent | Where-Object {$_ -match ' E! '} | ForEach-Object {$_.ToString()});Fieldexclude=($config -match 'fieldexclude =')} | ConvertTo-Json -Compress
'''
    result = run(host, script)
    if result.returncode:
        raise RuntimeError(result.stderr)
    value = json.loads(result.stdout)
    if (value['Hostname'].lower() != 'laserlab' + host or value['State'] != 'Running'
            or value['StartMode'] != 'Auto' or value['Errors'] or not value['Fieldexclude']):
        raise RuntimeError(value)
    return {'target': host, **value}


def check_linux(host):
    args = ['systemctl', 'show', 'telegraf',
            '--property=ActiveState,SubState,UnitFileState,User,InvocationID']
    if host != 'linux0':
        args = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host, *args]
    result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=20)
    value = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if (value.get('ActiveState') != 'active' or value.get('SubState') != 'running'
            or value.get('UnitFileState') != 'enabled' or value.get('User') != 'telegraf'):
        raise RuntimeError({host: value})
    return {'target': host, **value}


def main():
    metrics = []
    selector = 'host=~"' + '|'.join(HOSTS) + '"'
    for name in ['cpu_usage_idle', 'mem_used_percent', 'disk_used_percent',
                 'diskio_read_bytes', 'net_bytes_recv', 'system_uptime', 'swap_used_percent']:
        result = query('count by(host) (' + name + '{' + selector + '})')
        present = {r['metric']['host']: float(r['value'][1]) for r in result}
        if set(present) != set(HOSTS):
            raise RuntimeError(f'{name}: missing hosts, got {present}')
        metrics.append({'metric': name, 'series': present})
    ages = {r['metric']['host']: float(r['value'][1]) for r in
            query('lag(system_uptime{' + selector + '}[10m])')}
    if set(ages) != set(HOSTS) or any(not 0 <= age < 60 for age in ages.values()):
        raise RuntimeError(f'Stale or missing telemetry: {ages}')
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        services = list(executor.map(check_windows, WINDOWS_HOSTS))
        linux_services = list(executor.map(check_linux, LINUX_HOSTS))
    receipt = {'verified_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
               'metrics': metrics, 'report_age_seconds': ages,
               'linux_services': linux_services, 'windows_services': services}
    (ROOT / 'deployment/verification.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(f'{len(HOSTS)} machines, {len(metrics)} metric families, '
          f'{len(linux_services)} Linux and {len(services)} Windows automatic services: OK')
    print('Latest report ages (seconds):', ages)


if __name__ == '__main__':
    main()
