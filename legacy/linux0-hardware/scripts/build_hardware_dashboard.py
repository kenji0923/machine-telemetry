#!/usr/bin/env python3
"""Build the Linux0 hardware bottleneck dashboard using existing datasources."""
import json
from pathlib import Path

UID = 'linux0-hardware'
HW = {'type': 'prometheus', 'uid': 'linux0-process-history'}
MACHINE = {'type': 'prometheus', 'uid': 'dfdmpri8s8miob'}


def build():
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

    panel('Last hardware sample age', [('lag(hw_collector_interval_seconds{host="linux0"}[30d])', '')],
          's', 0, 0, w=6, h=4, kind='stat')
    for i, (key, label) in enumerate([('core', 'CPU counters'), ('dram', 'DRAM counters'), ('l3', 'L3 counters')]):
        item = panel(label, [(f'hw_collector_{key}_complete{{host="linux0"}}', '')],
                     'short', 6 + 6 * i, 0, w=6, h=4, kind='stat')
        item['fieldConfig']['defaults']['mappings'] = [{'type': 'value', 'options': {
            '0': {'text': 'Incomplete', 'color': 'red'}, '1': {'text': 'Available', 'color': 'green'}}}]
    panels.append({'id': len(panels) + 1, 'type': 'text', 'title': 'Reading these measurements',
        'gridPos': {'x': 0, 'y': 4, 'w': 24, 'h': 5}, 'options': {'mode': 'markdown', 'content':
        '**10-second counter intervals · 30-day retention · all processes, whole machine.** '
        'DRAM bandwidth is estimated from UMC read/write CAS counts × 64 bytes. '
        'It is not attributed to individual programs. Compare with the process-history dashboard.\n\n'
        'CPU usage alone cannot separate computation from memory stalls. Pipeline percentages are AMD '
        'dispatch-slot estimates, not elapsed-time percentages. Non-memory backend stalls also include '
        'dependencies and execution-resource limits. Memory stalls can be latency-related even at low bandwidth. '
        'There is no measured sustainable-bandwidth ceiling yet, so this dashboard does not label bandwidth saturation. '
        'L3 misses include coherence/state-change requests; cache misses × 64 is not DRAM bandwidth.\n\n'
        'Counter groups running less than 95% of enabled time are omitted. Missing data is never filled with zero. '
        'Check sample age, coverage and delivery errors before interpreting a quiet graph.'}})
    panel('DRAM bandwidth — whole machine', [(f'hw_dram_{direction}_bytes_per_second{{host="linux0",controller="total"}}', label)
          for direction, label in [('read', 'Read'), ('write', 'Write'), ('total', 'Read + write')]], 'Bps', 0, 9)
    panel('Backend stalls — slot estimates', [(f'hw_cpu_backend_{key}_percent{{host="linux0",cpu="total"}}', label)
          for key, label in [('memory', 'Memory subsystem'), ('cpu', 'Non-memory backend'), ('total', 'All backend stalls')]],
          'percent', 12, 9)
    panel('DRAM bandwidth by controller', [('hw_dram_total_bytes_per_second{host="linux0",controller!="total"}', '{{controller}}')],
          'Bps', 0, 17)
    panel('CPU execution / I/O wait', [
        ('100 - cpu_usage_idle{host="linux0",cpu="cpu-total"} - cpu_usage_iowait{host="linux0",cpu="cpu-total"}', 'Executing'),
        ('cpu_usage_iowait{host="linux0",cpu="cpu-total"}', 'I/O wait')], 'percent', 12, 17, ds=MACHINE)
    panel('Instructions per cycle', [('hw_cpu_ipc{host="linux0",cpu="total"}', 'Cycle-weighted IPC')], 'short', 0, 25,
          description='IPC alone is not a memory-bottleneck test. SMT and instruction mix affect it.')
    panel('L3 cache accesses / misses', [(f'hw_l3_{key}_per_second{{host="linux0",domain="total"}}', label)
          for key, label in [('accesses', 'Accesses'), ('misses', 'Misses')]], 'ops', 12, 25)
    panel('L3 miss percentage', [('hw_l3_miss_percent{host="linux0",domain="total"}', 'L3 misses / accesses')], 'percent', 0, 33)
    panel('RAM available / swap used', [('mem_available{host="linux0"}', 'RAM available'),
          ('swap_used{host="linux0"}', 'Swap used')], 'bytes', 12, 33, ds=MACHINE)
    panel('CPU IPC by logical CPU', [('hw_cpu_ipc{host="linux0",cpu!="total"}', 'CPU {{cpu}}')], 'short', 0, 41)
    panel('Memory stalls by logical CPU', [('hw_cpu_backend_memory_percent{host="linux0",cpu!="total"}', 'CPU {{cpu}}')],
          'percent', 12, 41)
    panel('Counter scheduling coverage', [('hw_counter_running_ratio{host="linux0"}', '{{group}}')], 'percentunit', 0, 49,
          description='At least 0.95 is required. Competing profilers can cause multiplexing.')
    panel('Collector CPU usage', [('hw_collector_collector_cpu_percent{host="linux0"}', 'Collector (% of one logical CPU)')],
          'percent', 12, 49, description='Collector CPU accounting; does not measure application slowdown.')
    panel('Delivery queue / errors', [(f'hw_collector_{key}{{host="linux0"}}', label) for key, label in [
        ('pending_batches', 'Pending batches'), ('delivery_errors_total', 'Delivery errors (cumulative)'),
        ('dropped_batches_total', 'Dropped batches (cumulative)')]], 'short', 0, 57)
    panel('Actual collection interval', [('hw_collector_interval_seconds{host="linux0"}', 'Interval')], 's', 12, 57)
    return {'id': None, 'uid': UID, 'title': 'Linux0 Hardware Bottlenecks',
        'description': 'CPU pipeline estimates, L3 cache and DRAM bandwidth from Zen 5 performance counters.',
        'tags': ['telemetry', 'linux', 'hardware'], 'timezone': 'browser', 'schemaVersion': 41,
        'version': 0, 'editable': False, 'graphTooltip': 1, 'refresh': '30s',
        'time': {'from': 'now-6h', 'to': 'now'}, 'templating': {'list': []}, 'annotations': {'list': []},
        'panels': panels, 'links': [
            {'title': 'Computer', 'type': 'link', 'url': '/d/kslhk2w/computer', 'keepTime': True},
            {'title': 'Process history', 'type': 'link', 'url': '/d/linux0-process-history', 'keepTime': True}]}


if __name__ == '__main__':
    destination = Path(__file__).resolve().parents[1] / 'dashboards/linux0-hardware.json'
    destination.write_text(json.dumps(build(), indent=2) + '\n')
    print(destination)
