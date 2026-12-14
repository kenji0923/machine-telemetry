#!/usr/bin/env python3
"""Build an English dashboard for the existing VictoriaMetrics datasource."""
import json
from pathlib import Path

DS = {'type': 'prometheus', 'uid': '${DS_VM}'}
SELECT = 'host=~"${machine:regex}",host!=""'
panels = []


def panel(title, unit, queries, x, y, width=12, height=8, kind='timeseries',
          description='', percent=False):
    defaults = {'unit': unit, 'color': {'mode': 'palette-classic'},
                'custom': {'lineWidth': 1, 'fillOpacity': 5, 'spanNulls': False},
                'thresholds': {'mode': 'absolute', 'steps': [
                    {'color': 'green', 'value': None}, {'color': 'red', 'value': 90}]}}
    if percent:
        defaults.update(min=0, max=100)
    targets = [{'refId': chr(65 + i), 'expr': query, 'legendFormat': legend,
                'datasource': DS, 'editorMode': 'code',
                'instant': kind == 'stat', 'range': kind != 'stat'}
               for i, (query, legend) in enumerate(queries)]
    options = ({'colorMode': 'value', 'graphMode': 'none', 'textMode': 'value_and_name',
                'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False}}
               if kind == 'stat' else
               {'legend': {'displayMode': 'list', 'placement': 'bottom'},
                'tooltip': {'mode': 'multi', 'sort': 'desc'}})
    value = {'id': len(panels) + 1, 'title': title, 'type': kind, 'datasource': DS,
             'description': description, 'gridPos': {'x': x, 'y': y, 'w': width, 'h': height},
             'targets': targets, 'fieldConfig': {'defaults': defaults, 'overrides': []},
             'options': options}
    panels.append(value)
    return value


def build():
    panels.clear()
    age = f'lag(system_uptime{{{SELECT}}}[30d])'
    panel('Last report age', 's', [(age, '{{host}}')], 0, 0, 8, 5, 'stat',
          'Time since the latest received sample. Values over 60 seconds indicate stale telemetry. '
          'A machine with no data in the last 30 days is absent, not healthy.')
    panels[-1]['fieldConfig']['defaults']['thresholds']['steps'][1]['value'] = 60
    panel('Uptime', 's', [(f'system_uptime{{{SELECT}}}', '{{host}}')], 8, 0, 8, 5, 'stat')
    panel('Logical CPU cores', 'short', [(f'system_n_cpus{{{SELECT}}}', '{{host}}')],
          16, 0, 8, 5, 'stat')
    panel('CPU usage', 'percent', [(f'100 - cpu_usage_idle{{{SELECT},cpu="cpu-total"}}', '{{host}}')],
          0, 5, percent=True)
    panel('Memory usage', 'percent', [(f'mem_used_percent{{{SELECT}}}', '{{host}}')],
          12, 5, percent=True)
    panel('Memory used and available', 'bytes', [
        (f'mem_used{{{SELECT}}}', '{{host}} used'),
        (f'mem_available{{{SELECT}}}', '{{host}} available')], 0, 13)
    panel('Disk space used', 'percent', [(f'disk_used_percent{{{SELECT}}}', '{{host}} {{path}}')],
          12, 13, percent=True)
    panel('Disk space available', 'bytes', [(f'disk_free{{{SELECT}}}', '{{host}} {{path}}')], 0, 21)
    panel('Swap / page file usage', 'percent', [(f'swap_used_percent{{{SELECT}}}', '{{host}}')],
          12, 21, percent=True,
          description='Linux swap and Windows page file accounting have different OS semantics.')
    panel('Disk read throughput', 'Bps',
          [(f'rate(diskio_read_bytes{{{SELECT}}}[$__rate_interval])', '{{host}} {{name}}')], 0, 29)
    panel('Disk write throughput', 'Bps',
          [(f'rate(diskio_write_bytes{{{SELECT}}}[$__rate_interval])', '{{host}} {{name}}')], 12, 29)
    panel('Network receive throughput', 'Bps',
          [(f'rate(net_bytes_recv{{{SELECT}}}[$__rate_interval])', '{{host}} {{interface}}')], 0, 37)
    panel('Network transmit throughput', 'Bps',
          [(f'rate(net_bytes_sent{{{SELECT}}}[$__rate_interval])', '{{host}} {{interface}}')], 12, 37)
    panel('Processes', 'short', [(f'processes_total{{{SELECT}}} or '
                               f'win_system_Processes{{{SELECT}}}', '{{host}}')], 0, 45)
    panel('CPU usage by core', 'percent',
          [(f'100 - cpu_usage_idle{{{SELECT},cpu!="cpu-total"}}', '{{host}} {{cpu}}')],
          12, 45, percent=True)
    panel('Network errors', 'ops', [
        (f'rate(net_err_in{{{SELECT}}}[$__rate_interval])', '{{host}} {{interface}} receive'),
        (f'rate(net_err_out{{{SELECT}}}[$__rate_interval])', '{{host}} {{interface}} transmit')], 0, 53)
    panel('Load average (Linux)', 'short', [
        (f'system_load1{{{SELECT},os="linux"}}', '{{host}} 1 min'),
        (f'system_load5{{{SELECT},os="linux"}}', '{{host}} 5 min'),
        (f'system_load15{{{SELECT},os="linux"}}', '{{host}} 15 min')], 12, 53,
        description='Load averages are available on Linux only.')
    return {
        'id': None, 'uid': 'machine-telemetry', 'title': 'Machine Telemetry',
        'description': 'Linux and Windows machine health. Samples every 10 seconds. '
                       'Select machines to compare; stale or missing data must not be treated as healthy.',
        'tags': ['telemetry', 'linux', 'windows'], 'timezone': 'browser',
        'schemaVersion': 41, 'version': 0, 'editable': True, 'graphTooltip': 1,
        'refresh': '10s', 'time': {'from': 'now-1h', 'to': 'now'},
        'timepicker': {'refresh_intervals': ['10s', '30s', '1m', '5m']},
        'annotations': {'list': []}, 'links': [], 'panels': panels,
        'templating': {'list': [
            {'name': 'DS_VM', 'label': 'Data source', 'type': 'datasource',
             'query': 'prometheus', 'refresh': 1, 'regex': '', 'options': []},
            {'name': 'machine', 'label': 'Machine', 'type': 'query', 'datasource': DS,
             'query': {'query': 'label_values(system_uptime{host!=""}, host)', 'refId': 'MachineVariable'},
             'definition': 'label_values(system_uptime{host!=""}, host)',
             'refresh': 1, 'sort': 1, 'multi': True, 'includeAll': True,
             'allValue': '.+', 'options': [],
             'current': {'selected': True, 'text': ['All'], 'value': ['$__all']}}
        ]}}


if __name__ == '__main__':
    output = Path(__file__).resolve().parents[1] / 'dashboards' / 'machine-telemetry.json'
    output.write_text(json.dumps(build(), indent=2) + '\n')
    print(output)
