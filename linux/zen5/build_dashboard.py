#!/usr/bin/env python3
"""Builds the Grafana dashboard for the Zen 5 hardware counters.

The dashboard has a host selector, so one dashboard serves every machine that
runs collect_hardware.py; with --host it shows that machine only. Give the UID of the Prometheus-type datasource of
the VictoriaMetrics database that holds the counters: the main database,
where the Telegraf relay stores them with the machine metrics. The CPU, I/O
wait, RAM and swap panels read the Telegraf metrics from the same datasource,
or from --machine-datasource if they are elsewhere. Import the output in Grafana (Dashboards > New >
Import) or provision it as a file.

Usage: build_dashboard.py --datasource UID [--machine-datasource UID]
                          [--host HOST] [--uid UID] [--title TITLE]
                          [--link TITLE=URL]... [--output FILE]
"""
import argparse
import json
import re
import sys


def build(datasource, machine_datasource=None, uid='zen5-hardware',
          title='Zen 5 Hardware Bottlenecks', links=(), host=None):
    HW = {'type': 'prometheus', 'uid': datasource}
    MACHINE = {'type': 'prometheus', 'uid': machine_datasource or datasource}
    panels = []
    def panel(title, queries, unit, x, y, w=12, h=8, kind='timeseries', description='', ds=HW):
        panels.append({'id': len(panels) + 1, 'type': kind, 'title': title,
            'description': description, 'gridPos': {'x': x, 'y': y, 'w': w, 'h': h},
            'datasource': ds, 'targets': [{'refId': chr(65 + i), 'expr': expr,
                'legendFormat': label, 'datasource': ds, 'editorMode': 'code',
                'instant': kind == 'stat', 'range': kind != 'stat'}
                for i, (expr, label) in enumerate(queries)],
            'fieldConfig': {'defaults': {'unit': unit, 'min': 0,
                'noValue': 'No valid samples', 'color': {'mode': 'palette-classic'},
                'custom': {'lineWidth': 1, 'fillOpacity': 3, 'spanNulls': False}}, 'overrides': []},
            'options': ({'graphMode': 'none', 'colorMode': 'value',
                         'reduceOptions': {'calcs': ['lastNotNull'], 'fields': '', 'values': False}}
                        if kind == 'stat' else {'tooltip': {'mode': 'multi'},
                        'legend': {'displayMode': 'table', 'placement': 'bottom', 'calcs': ['mean', 'max']}})})
        return panels[-1]

    panel('Last hardware sample age', [('lag(hw_collector_interval_seconds{host="$host"}[30d])', '')],
          's', 0, 0, w=6, h=4, kind='stat')
    for i, (key, label) in enumerate([('core', 'CPU counters'), ('dram', 'DRAM counters'), ('l3', 'L3 counters')]):
        item = panel(label, [(f'hw_collector_{key}_complete{{host="$host"}}', '')],
                     'short', 6 + 6 * i, 0, w=6, h=4, kind='stat')
        item['fieldConfig']['defaults']['mappings'] = [{'type': 'value', 'options': {
            '0': {'text': 'Incomplete', 'color': 'red'}, '1': {'text': 'Available', 'color': 'green'}}}]
    panels.append({'id': len(panels) + 1, 'type': 'text', 'title': 'Reading these measurements',
        'gridPos': {'x': 0, 'y': 4, 'w': 24, 'h': 5}, 'options': {'mode': 'markdown', 'content':
        '**10-second counter intervals · all processes, whole machine.** '
        'DRAM bandwidth is estimated from UMC read/write CAS counts × 64 bytes. '
        'It is not attributed to individual programs; compare with process history where it is recorded.\n\n'
        'CPU usage alone cannot separate computation from memory stalls. Pipeline percentages are AMD '
        'dispatch-slot estimates, not elapsed-time percentages. Non-memory backend stalls also include '
        'dependencies and execution-resource limits. Memory stalls can be latency-related even at low bandwidth. '
        'There is no measured sustainable-bandwidth ceiling yet, so this dashboard does not label bandwidth saturation. '
        'L3 misses include coherence/state-change requests; cache misses × 64 is not DRAM bandwidth.\n\n'
        'Counter groups running less than 95% of enabled time are omitted. Missing data is never filled with zero. '
        'Check sample age, coverage and delivery errors before interpreting a quiet graph.'}})
    panel('DRAM bandwidth — whole machine', [(f'hw_dram_{direction}_bytes_per_second{{host="$host",controller="total"}}', label)
          for direction, label in [('read', 'Read'), ('write', 'Write'), ('total', 'Read + write')]], 'Bps', 0, 9)
    panel('Backend stalls — slot estimates', [(f'hw_cpu_backend_{key}_percent{{host="$host",cpu="total"}}', label)
          for key, label in [('memory', 'Memory subsystem'), ('cpu', 'Non-memory backend'), ('total', 'All backend stalls')]],
          'percent', 12, 9)
    panel('DRAM bandwidth by controller', [('hw_dram_total_bytes_per_second{host="$host",controller!="total"}', '{{controller}}')],
          'Bps', 0, 17)
    panel('CPU execution / I/O wait', [
        ('100 - cpu_usage_idle{host="$host",cpu="cpu-total"} - cpu_usage_iowait{host="$host",cpu="cpu-total"}', 'Executing'),
        ('cpu_usage_iowait{host="$host",cpu="cpu-total"}', 'I/O wait')], 'percent', 12, 17, ds=MACHINE)
    panel('Instructions per cycle', [('hw_cpu_ipc{host="$host",cpu="total"}', 'Cycle-weighted IPC')], 'short', 0, 25,
          description='IPC alone is not a memory-bottleneck test. SMT and instruction mix affect it.')
    panel('L3 cache accesses / misses', [(f'hw_l3_{key}_per_second{{host="$host",domain="total"}}', label)
          for key, label in [('accesses', 'Accesses'), ('misses', 'Misses')]], 'ops', 12, 25)
    panel('L3 miss percentage', [('hw_l3_miss_percent{host="$host",domain="total"}', 'L3 misses / accesses')], 'percent', 0, 33)
    panel('RAM available / swap used', [('mem_available{host="$host"}', 'RAM available'),
          ('swap_used{host="$host"}', 'Swap used')], 'bytes', 12, 33, ds=MACHINE)
    panel('CPU IPC by logical CPU', [('hw_cpu_ipc{host="$host",cpu!="total"}', 'CPU {{cpu}}')], 'short', 0, 41)
    panel('Memory stalls by logical CPU', [('hw_cpu_backend_memory_percent{host="$host",cpu!="total"}', 'CPU {{cpu}}')],
          'percent', 12, 41)
    panel('Counter scheduling coverage', [('hw_counter_running_ratio{host="$host"}', '{{group}}')], 'percentunit', 0, 49,
          description='At least 0.95 is required. Competing profilers can cause multiplexing.')
    panel('Collector CPU usage', [('hw_collector_collector_cpu_percent{host="$host"}', 'Collector (% of one logical CPU)')],
          'percent', 12, 49, description='Collector CPU accounting; does not measure application slowdown.')
    panel('Delivery queue / errors', [(f'hw_collector_{key}{{host="$host"}}', label) for key, label in [
        ('pending_batches', 'Pending batches'), ('delivery_errors_total', 'Delivery errors (cumulative)'),
        ('dropped_batches_total', 'Dropped batches (cumulative)')]], 'short', 0, 57)
    panel('Actual collection interval', [('hw_collector_interval_seconds{host="$host"}', 'Interval')], 's', 12, 57)
    variable = {'name': 'host', 'label': 'Host', 'type': 'query', 'datasource': HW,
        'query': {'query': 'label_values(hw_collector_interval_seconds, host)', 'refId': 'host'},
        'definition': 'label_values(hw_collector_interval_seconds, host)', 'refresh': 2,
        'sort': 1, 'multi': False, 'includeAll': False}
    if host:
        # One machine: the queries name it, and there is no selector.
        text = json.dumps(panels).replace('$host', host)
        panels[:] = json.loads(text)
    return {'id': None, 'uid': uid, 'title': title,
        'description': 'CPU pipeline estimates, L3 cache and DRAM bandwidth from Zen 5 performance counters.',
        'tags': ['telemetry', 'linux', 'hardware'], 'timezone': 'browser', 'schemaVersion': 41,
        'version': 0, 'editable': False, 'graphTooltip': 1, 'refresh': '30s',
        'time': {'from': 'now-6h', 'to': 'now'}, 'templating': {'list': [] if host else [variable]}, 'annotations': {'list': []},
        'panels': panels, 'links': [
            {'title': name, 'type': 'link', 'url': url, 'keepTime': True} for name, url in links]}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--datasource', required=True,
                        help='UID of the datasource of the hardware counters')
    parser.add_argument('--machine-datasource', help='UID of the Telegraf machine metrics datasource, if not --datasource')
    parser.add_argument('--host', help='show this machine only, without the host selector')
    parser.add_argument('--uid', default='zen5-hardware')
    parser.add_argument('--title', default='Zen 5 Hardware Bottlenecks')
    parser.add_argument('--link', action='append', default=[], metavar='TITLE=URL',
                        help='link to another dashboard, for example Computer=/d/kslhk2w/computer')
    parser.add_argument('--output', help='file to write (default: standard output)')
    args = parser.parse_args()
    links = [item.split('=', 1) for item in args.link]
    if any(len(link) != 2 for link in links):
        parser.error('--link takes TITLE=URL')
    if args.host and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', args.host):
        parser.error('Invalid host: ' + args.host)
    text = json.dumps(build(args.datasource, args.machine_datasource, args.uid, args.title, links,
                            args.host),
                      indent=2) + '\n'
    if args.output:
        with open(args.output, 'w') as f:
            f.write(text)
    else:
        sys.stdout.write(text)


if __name__ == '__main__':
    main()
