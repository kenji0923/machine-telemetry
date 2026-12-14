#!/usr/bin/env python3
"""Build the English process-history dashboard with historical (including exited PID) rankings."""
import json
from pathlib import Path

PROCESS_DS = {'type': 'prometheus', 'uid': 'linux0-process-history'}
MACHINE_DS = {'type': 'prometheus', 'uid': 'dfdmpri8s8miob'}
SELECT = 'host="linux0",user=~"${user:regex}",name=~"${program:regex}",pid=~"${pid:regex}"'
LEGEND = '{{name}} [{{pid}}] {{user}} • {{started}}'


def build():
    panels = []
    def panel(title, queries, unit, x, y, w=12, h=8, kind='timeseries',
              description='', ds=PROCESS_DS):
        instant = kind in ('stat', 'table')
        targets = [{'refId': chr(65 + n), 'expr': query, 'legendFormat': legend,
                    'datasource': ds, 'editorMode': 'code', 'instant': instant,
                    'range': not instant, 'format': 'table' if kind == 'table' else 'time_series'}
                   for n, (query, legend) in enumerate(queries)]
        defaults = {'unit': unit, 'min': 0, 'color': {'mode': 'palette-classic'},
                    'custom': {'lineWidth': 1, 'fillOpacity': 3, 'spanNulls': False},
                    'noValue': 'No samples'}
        options = {'tooltip': {'mode': 'multi', 'sort': 'desc'},
                   'legend': {'displayMode': 'table', 'placement': 'bottom', 'calcs': ['max']}}
        if kind == 'stat':
            options = {'graphMode': 'none', 'colorMode': 'value',
                       'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False}}
        elif kind == 'table':
            options = {'showHeader': True, 'sortBy': [{'displayName': title, 'desc': True}],
                       'cellHeight': 'sm', 'footer': {'show': False}}
        item = {'id': len(panels) + 1, 'type': kind, 'title': title, 'description': description,
                'gridPos': {'x': x, 'y': y, 'w': w, 'h': h}, 'datasource': ds,
                'targets': targets, 'fieldConfig': {'defaults': defaults, 'overrides': []},
                'options': options}
        if kind == 'table':
            item['transformations'] = [{'id': 'organize', 'options': {
                'excludeByName': {'Time': True, '__name__': True, 'host': True, 'uid': True, 'instance': True},
                'indexByName': {'name': 0, 'pid': 1, 'user': 2, 'started': 3, 'Value': 4},
                'renameByName': {'name': 'Program', 'pid': 'PID', 'user': 'User',
                                 'started': 'Started (UTC)', 'Value': title}}}]
            item['fieldConfig']['overrides'] = [{'matcher': {'id': 'byName', 'options': field},
                                                 'properties': [{'id': 'unit', 'value': 'string'}]}
                                                for field in ['Program', 'PID', 'User', 'Started (UTC)']]
        panels.append(item)
        return item

    age = panel('Last process sample age', [('lag(proc_history_collector_recorded{host="linux0"}[30d])', '')],
                's', 0, 0, 8, 4, 'stat', 'Age at the end of the selected time range. Over 30 seconds means a collection gap.')
    age['fieldConfig']['defaults']['thresholds'] = {'mode': 'absolute', 'steps': [
        {'color': 'green', 'value': None}, {'color': 'orange', 'value': 30}, {'color': 'red', 'value': 60}]}
    panel('Recorded processes', [('proc_history_collector_recorded{host="linux0"}', '')],
          'short', 8, 0, 8, 4, 'stat', 'User-space processes captured in the most recent sample.')
    gap = panel('Unreadable processes / I/O', [
        ('proc_history_collector_unreadable{host="linux0"} + proc_history_collector_io_unreadable{host="linux0"}', '')],
        'short', 16, 0, 8, 4, 'stat', 'Must be zero for complete cross-user coverage. Missing I/O is never reported as zero bytes.')
    gap['fieldConfig']['defaults']['thresholds'] = {'mode': 'absolute', 'steps': [
        {'color': 'green', 'value': None}, {'color': 'red', 'value': 1}]}
    panels.append({'id': 4, 'type': 'text', 'title': 'How to investigate a freeze',
                   'gridPos': {'x': 0, 'y': 4, 'w': 24, 'h': 4},
                   'options': {'mode': 'markdown', 'content':
                   'Set the time range to the minutes before the freeze. The four rankings include **exited processes** '
                   'observed in that range. Filter by User, Program and PID to inspect a suspect. **Started (UTC)** '
                   'distinguishes reused PIDs; the stored identity also includes boot ID and start ticks.\n\n'
                   '**10-second samples · 30-day retention.** Processes that live entirely between samples can be missed. '
                   'RSS is approximate and includes shared pages; process swap excludes shared-memory swap. '
                   'Storage I/O includes waited-for children and is not safely additive across the process tree. '
                   'Command lines and environment variables are not collected.'}})
    for metric, title, x, y in [('rss_bytes', 'Peak RSS', 0, 8), ('swap_bytes', 'Peak swap', 12, 8),
                                ('read_bytes', 'Storage bytes read', 0, 18), ('write_bytes', 'Storage bytes written', 12, 18)]:
        expr = (f'max_over_time(proc_history_{metric}{{{SELECT}}}[$__range])' if metric.endswith('ss_bytes') or metric == 'swap_bytes'
                else f'increase(proc_history_{metric}{{{SELECT}}}[$__range])')
        panel(title, [(f'topk(15, {expr})', LEGEND)], 'bytes', x, y, h=10, kind='table',
              description='Top 15 process instances in the selected time range, including exited processes. '
                          'I/O volume is the observed counter increase; activity before the first sample may be missed.')
    for metric, title, unit, x, y, rate in [
        ('rss_bytes', 'Process RSS', 'bytes', 0, 28, False),
        ('swap_bytes', 'Process swap', 'bytes', 12, 28, False),
        ('read_bytes', 'Process storage read rate', 'Bps', 0, 36, True),
        ('write_bytes', 'Process storage write rate', 'Bps', 12, 36, True),
        ('cpu_seconds', 'Process CPU usage', 'percent', 0, 44, True),
        ('major_faults', 'Process major page faults', 'ops', 12, 44, True),
        ('read_chars', 'Process logical read rate', 'Bps', 0, 52, True),
        ('write_chars', 'Process logical write rate', 'Bps', 12, 52, True)]:
        expr = f'proc_history_{metric}{{{SELECT}}}'
        if rate:
            expr = f'rate({expr}[$__rate_interval])'
        if metric == 'cpu_seconds':
            expr = '100 * ' + expr
        panel(title, [(f'topk_max(10, {expr})', LEGEND)], unit, x, y,
              description='The 10 process instances with the highest peaks in this time range. '
                          'Filter to inspect others. CPU: 100% = one fully used logical CPU. '
                          'Logical I/O includes cached file access and pipes; storage I/O uses /proc/PID/io read_bytes/write_bytes.')
    panel('Memory available / swap used', [('mem_available{host="linux0"}', 'Memory available'),
          ('swap_used{host="linux0"}', 'Swap used')], 'bytes', 0, 60, ds=MACHINE_DS)
    panel('CPU I/O wait / busy', [('cpu_usage_iowait{host="linux0",cpu="cpu-total"}', 'I/O wait'),
          ('100 - cpu_usage_idle{host="linux0",cpu="cpu-total"}', 'Busy')], 'percent', 12, 60, ds=MACHINE_DS)
    panel('Processes in uninterruptible sleep', [
        (f'sum(proc_history_blocked{{{SELECT}}})', 'Selected processes in D state')], 'short', 0, 68,
        description='D state often indicates I/O waiting. This respects the process filters.')
    panel('Collector duration', [('proc_history_collector_duration_seconds{host="linux0"}', 'Scan duration')],
          's', 12, 68, description='Actual /proc scan time; collection timeout is 8 seconds.')
    panel('Delivery buffer / dropped metrics', [
        ('internal_write_buffer_size{host="linux0"}', '{{output}} queued'),
        ('increase(internal_write_metrics_dropped{host="linux0"}[$__rate_interval])', '{{output}} dropped')],
          'short', 0, 76, description='A growing queue or dropped samples indicates incomplete database history. '
          'The bounded local samples.influx files can be replayed after recovery.')
    panel('Process I/O coverage over time', [
        ('proc_history_collector_io_unreadable{host="linux0"}', 'I/O unreadable'),
        ('proc_history_collector_unreadable{host="linux0"}', 'Process unreadable'),
        ('proc_history_collector_exited{host="linux0"}', 'Exited during scan')], 'short', 12, 76,
        description='Permission failures should remain zero. A few exits during a scan are expected.')
    variables = []
    for name, label, key, selector in [
        ('user', 'User', 'user', 'host="linux0"'),
        ('program', 'Program', 'name', 'host="linux0",user=~"${user:regex}"'),
        ('pid', 'PID', 'pid', 'host="linux0",user=~"${user:regex}",name=~"${program:regex}"')]:
        query = f'label_values(proc_history_rss_bytes{{{selector}}}, {key})'
        variables.append({'name': name, 'label': label, 'type': 'query', 'datasource': PROCESS_DS,
                          'query': {'query': query, 'refId': name}, 'definition': query,
                          'refresh': 2, 'sort': 1, 'multi': True, 'includeAll': True, 'allValue': '.*',
                          'options': [], 'current': {'selected': True, 'text': ['All'], 'value': ['$__all']}})
    return {'id': None, 'uid': 'linux0-process-history', 'title': 'Linux0 Process History',
            'description': 'Per-process memory, swap and I/O history. All user-space processes every 10 seconds; '
                           '30-day retention. Historical rankings include exited processes.',
            'tags': ['telemetry', 'linux', 'processes'], 'timezone': 'browser',
            'schemaVersion': 41, 'version': 0, 'editable': True, 'graphTooltip': 1, 'refresh': '30s',
            'time': {'from': 'now-1h', 'to': 'now'},
            'timepicker': {'refresh_intervals': ['10s', '30s', '1m', '5m']},
            'annotations': {'list': []}, 'templating': {'list': variables}, 'panels': panels,
            'links': [{'title': 'Computer — machine overview', 'type': 'link',
                       'url': '/d/kslhk2w/computer', 'includeVars': False, 'keepTime': True, 'targetBlank': False}]}


if __name__ == '__main__':
    output = Path(__file__).resolve().parents[1] / 'dashboards/linux0-process-history.json'
    output.write_text(json.dumps(build(), indent=2) + '\n')
    print(output)
