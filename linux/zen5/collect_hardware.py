#!/usr/bin/env python3
"""Count AMD Zen 5 PMCs through perf_event_open, without sampling interrupts.

Every interval (10 s by default) it reads, for the whole machine: cycles,
instructions and backend stall estimates per logical CPU, L3 accesses and
misses per L3 domain, and DRAM read/write commands per memory controller
(UMC). It sends them in InfluxDB line protocol, tagged host=<name> and
os=linux like the Telegraf metrics, to --write-url: normally the lab's
Telegraf relay, which stores them in the main databases with the other
machine metrics. It keeps a bounded local copy in the state directory. --probe reads one interval, prints JSON and writes nothing.

Needs CAP_PERFMON (or root). See README.html next to this file.
"""
import argparse
from collections import deque
import ctypes
import fcntl
import json
import math
import os
from pathlib import Path
import platform
import re
import signal
import struct
import socket
import sys
import time
import urllib.parse
import urllib.request

# The event codes and formulae are those of Zen 5. They have been checked only on
# the CPU models in kVerifiedModels; others need --allow-unverified-model.
# Linux tools/perf/pmu-events/arch/x86/amdzen5/{pipeline,decode,execution,
# l3-cache,memory-controller,recommended}.json is the source of the events/formulae.
SYSFS = Path('/sys/bus/event_source/devices')
CORE_EVENTS = [('cycles', 0, 0), ('instructions', 0, 1),
               ('backend_slots', 4, 0x100001ea0),
               ('no_retire', 4, 0x02d6), ('load_not_complete', 4, 0xa2d6)]
MIN_RUNNING_RATIO = 0.95
MAX_PENDING = 360
# The Telegraf relay on linux0 (inputs.http_listener_v2), which writes to the
# main VictoriaMetrics and InfluxDB. A VictoriaMetrics or InfluxDB /write URL
# works as well.
kDefaultWriteUrl = 'http://192.168.1.5:8080/telegraf'
# AMD family 26 (0x1a) models checked against the upstream definitions:
# 68 (0x44) Granite Ridge, Ryzen 9000 desktop (linux0, Ryzen 5 9600X).
kVerifiedModels = {68: 'Granite Ridge'}


def cpu_list(text):
    result = []
    for part in text.strip().split(','):
        ends = [int(x) for x in part.split('-')]
        result.extend(range(ends[0], ends[-1] + 1))
    return result


def verify_cpu(allow_unverified=False):
    fields = dict(row.split(':', 1) for row in Path('/proc/cpuinfo').read_text().split('\n\n')[0].splitlines()
                  if ':' in row)
    fields = {k.strip(): v.strip() for k, v in fields.items()}
    identity = (fields['vendor_id'], int(fields['cpu family']), int(fields['model']))
    if platform.machine() != 'x86_64' or identity[:2] != ('AuthenticAMD', 26):
        raise RuntimeError(f'Not an AMD family 26 (Zen 5) CPU: {identity}')
    if identity[2] not in kVerifiedModels and not allow_unverified:
        raise RuntimeError(f'Zen 5 model {identity[2]} has not been verified; check the '
                           'counters with --probe --allow-unverified-model first')
    return fields['model name']


class CounterGroup:
    """A simultaneously scheduled event group, with enabled/running time checks."""
    def __init__(self, name, cpu, events):
        self.name, self.cpu, self.events = name, cpu, events
        self.fds = []
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        try:
            for _, kind, config in events:
                # perf_event_attr v0, 64 bytes. GROUP | TIME_ENABLED | TIME_RUNNING.
                attr = ctypes.create_string_buffer(struct.pack('<IIQQQQQIIQ',
                    kind, 64, config, 0, 0, 11, int(not self.fds), 0, 0, 0))
                fd = libc.syscall(ctypes.c_long(298), ctypes.byref(attr), ctypes.c_int(-1),
                                  ctypes.c_int(cpu), ctypes.c_int(self.fds[0] if self.fds else -1),
                                  ctypes.c_ulong(8))  # PERF_FLAG_FD_CLOEXEC
                if fd < 0:
                    error = ctypes.get_errno()
                    raise OSError(error, f'{name} on CPU {cpu}: {os.strerror(error)}; '
                                  'system-wide counting requires CAP_PERFMON (or root)')
                self.fds.append(fd)
            fcntl.ioctl(self.fds[0], 0x2403, 1)  # RESET, GROUP
            fcntl.ioctl(self.fds[0], 0x2400, 1)  # ENABLE, GROUP
        except BaseException:
            self.close()
            raise

    def read(self):
        count = len(self.events)
        raw = os.read(self.fds[0], (3 + count) * 8)
        if len(raw) != (3 + count) * 8:
            raise RuntimeError(f'Short counter read: {self.name}')
        values = struct.unpack('<' + 'Q' * (3 + count), raw)
        if values[0] != count:
            raise RuntimeError(f'Unexpected event count: {self.name}')
        return values[1:]

    def restart(self):
        """Disables and enables the group, so the kernel programs the counters afresh."""
        fcntl.ioctl(self.fds[0], 0x2401, 1)  # DISABLE, GROUP
        fcntl.ioctl(self.fds[0], 0x2400, 1)  # ENABLE, GROUP

    def close(self):
        for fd in reversed(self.fds):
            os.close(fd)
        self.fds.clear()


def open_groups(allow_unverified=False):
    verify_cpu(allow_unverified)
    groups = []
    try:
        for cpu in cpu_list(Path('/sys/devices/system/cpu/online').read_text()):
            groups.append(CounterGroup(f'cpu{cpu}', cpu, CORE_EVENTS))
        l3 = SYSFS / 'amd_l3'
        l3_type = int((l3 / 'type').read_text())
        for cpu in cpu_list((l3 / 'cpumask').read_text()):
            # All cores, all slices, both SMT threads. One group per L3 domain.
            mask = (1 << 47) | (1 << 46) | (3 << 56)
            groups.append(CounterGroup(f'l3_cpu{cpu}', cpu,
                [('accesses', l3_type, mask | 0xff04), ('misses', l3_type, mask | 0x0104)]))
        umcs = sorted(SYSFS.glob('amd_umc_[0-9]*'))
        if not umcs:
            raise RuntimeError('No AMD UMC PMU available; DRAM bandwidth cannot be measured')
        for pmu in umcs:
            if (pmu / 'format/event').read_text().strip() != 'config:0-7' or \
                    (pmu / 'format/rdwrmask').read_text().strip() != 'config:8-9':
                raise RuntimeError('Unverified UMC event format: ' + str(pmu))
            kind = int((pmu / 'type').read_text())
            cpus = cpu_list((pmu / 'cpumask').read_text())
            if len(cpus) != 1:
                raise RuntimeError('Review UMC topology before counting: ' + str(pmu))
            groups.append(CounterGroup(pmu.name, cpus[0],
                [('read_commands', kind, 0x10a), ('write_commands', kind, 0x20a)]))
        return groups
    except BaseException:
        for group in groups:
            group.close()
        raise


def delta(before, after):
    diff = [b - a for a, b in zip(before, after)]
    enabled, running, *counts = diff
    if min(diff) < 0 or enabled <= 0 or running <= 0 or running > enabled:
        return None, 0.0
    ratio = running / enabled
    if ratio < MIN_RUNNING_RATIO:
        return None, ratio
    return [x / ratio for x in counts], ratio


def core_metrics(counts, seconds):
    cycles, instructions, backend, no_retire, loads = counts
    result = {'cycles_per_second': cycles / seconds, 'instructions_per_second': instructions / seconds}
    if cycles > 0:
        result['ipc'] = instructions / cycles
        # AMD's slot-based estimates are not percentages of wall-clock time.
        fraction = loads / no_retire if no_retire else 0.0
        bound = backend / (8 * cycles)
        if 0 <= fraction <= 1 and 0 <= bound <= 1:
            result.update(backend_memory_percent=100 * bound * fraction,
                          backend_cpu_percent=100 * bound * (1 - fraction),
                          backend_total_percent=100 * bound)
    return result


def records(groups, before, after, seconds):
    output, core, umc, l3 = [], [], [], []
    for group, old, new in zip(groups, before, after):
        counts, ratio = delta(old, new)
        output.append(('hw_counter', {'group': group.name},
                       {'valid': int(counts is not None), 'running_ratio': ratio}))
        if counts is None:
            continue
        if group.name.startswith('cpu'):
            fields = core_metrics(counts, seconds)
            output.append(('hw_cpu', {'cpu': str(group.cpu)}, fields))
            core.append(fields)
        elif group.name.startswith('amd_umc_'):
            fields = dict(zip(('read_bytes_per_second', 'write_bytes_per_second'),
                              (count * 64 / seconds for count in counts)))
            fields['total_bytes_per_second'] = sum(fields.values())
            output.append(('hw_dram', {'controller': group.name}, fields))
            umc.append(fields)
        else:
            fields = dict(zip(('accesses_per_second', 'misses_per_second'),
                              (count / seconds for count in counts)))
            if counts[0] and counts[1] <= counts[0]:
                fields['miss_percent'] = 100 * counts[1] / counts[0]
            output.append(('hw_l3', {'domain': group.name}, fields))
            l3.append(fields)
    core_ok = len(core) == sum(g.name.startswith('cpu') for g in groups)
    dram_ok = len(umc) == sum(g.name.startswith('amd_umc_') for g in groups)
    l3_ok = len(l3) == sum(g.name.startswith('l3_') for g in groups)
    # A loaded host with UMC PMUs that always read zero must not appear to have spare bandwidth.
    dram_active = dram_ok and sum(x['total_bytes_per_second'] for x in umc) > 0
    l3_active = l3_ok and sum(x['accesses_per_second'] for x in l3) > 0
    if not dram_active:
        output = [r for r in output if r[0] != 'hw_dram']
    if not l3_active:
        output = [r for r in output if r[0] != 'hw_l3']
    if core_ok:
        fields = {key: sum(row[key] for row in core)
                  for key in ('cycles_per_second', 'instructions_per_second')}
        cycles = fields['cycles_per_second']
        if cycles:
            fields['ipc'] = fields['instructions_per_second'] / cycles
            for key in ('backend_memory_percent', 'backend_cpu_percent', 'backend_total_percent'):
                if all(key in row or row['cycles_per_second'] == 0 for row in core):
                    fields[key] = sum(row.get(key, 0) * row['cycles_per_second'] for row in core) / cycles
        output.append(('hw_cpu', {'cpu': 'total'}, fields))
    if dram_active:
        output.append(('hw_dram', {'controller': 'total'},
                       {key: sum(row[key] for row in umc) for key in umc[0]}))
    if l3_active:
        fields = {key: sum(row[key] for row in l3)
                  for key in ('accesses_per_second', 'misses_per_second')}
        if fields['misses_per_second'] <= fields['accesses_per_second']:
            fields['miss_percent'] = 100 * fields['misses_per_second'] / fields['accesses_per_second']
        output.append(('hw_l3', {'domain': 'total'}, fields))
    health = {'core_complete': int(core_ok), 'dram_complete': int(dram_active),
              'l3_complete': int(l3_active), 'interval_seconds': seconds,
              'groups': len(groups), 'events': sum(len(g.events) for g in groups)}
    return output, health


def line_protocol(items, host, timestamp):
    lines = []
    for measurement, tags, fields in items:
        labels = ','.join(f'{k}={v}' for k, v in {'host': host, 'os': 'linux', **tags}.items())
        values = ','.join(f'{k}={v}i' if isinstance(v, int) else f'{k}={v:.12g}'
                          for k, v in fields.items() if math.isfinite(v))
        if values:
            lines.append(f'{measurement},{labels} {values} {timestamp}')
    return ('\n'.join(lines) + '\n').encode()


class LocalCopy:
    """Bounded append-only recovery files, with names accepted by the replay tool."""
    def __init__(self, directory, max_bytes=16 * 1024 * 1024, archives=4):
        self.directory, self.max_bytes, self.archives = Path(directory), max_bytes, archives
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'samples.influx'

    def append(self, data):
        if self.path.exists() and self.path.stat().st_size + len(data) > self.max_bytes:
            (self.directory / f'samples.{self.archives}.influx').unlink(missing_ok=True)
            for i in range(self.archives - 1, 0, -1):
                source = self.directory / f'samples.{i}.influx'
                if source.exists():
                    source.replace(self.directory / f'samples.{i + 1}.influx')
            self.path.replace(self.directory / 'samples.1.influx')
        with self.path.open('ab') as handle:
            handle.write(data)


def write_url(url):
    """Checks the URL. A /write URL gets precision=ns, which the timestamps
    use; a Telegraf listener reads nanoseconds without it."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        raise ValueError('Not an http(s) URL: ' + url)
    if not parts.path.rstrip('/').endswith('/write'):
        return url
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k != 'precision']
    query.append(('precision', 'ns'))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


class Delivery:
    def __init__(self, url, limit=MAX_PENDING):
        self.url = url
        self.queue, self.limit = deque(), limit
        self.errors, self.dropped = 0, 0

    def append(self, payload):
        if len(self.queue) >= self.limit:
            self.queue.popleft()
            self.dropped += 1
        self.queue.append(payload)

    def flush(self):
        batch = list(self.queue)[:30]
        if not batch:
            return
        request = urllib.request.Request(self.url, data=b''.join(batch),
                                        headers={'Content-Type': 'text/plain'}, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                response.read()
        except OSError:
            self.errors += 1
        else:
            for _ in batch:
                self.queue.popleft()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default=os.environ.get('MACHINE_TELEMETRY_NAME') or
                        socket.gethostname().split('.')[0].lower(),
                        help='host label of the series (default: MACHINE_TELEMETRY_NAME or the hostname)')
    parser.add_argument('--write-url', default=os.environ.get('ZEN5_COUNTERS_WRITE_URL') or kDefaultWriteUrl,
                        help='Telegraf listener or /write URL (default: ZEN5_COUNTERS_WRITE_URL or '
                             + kDefaultWriteUrl + ')')
    parser.add_argument('--allow-unverified-model', action='store_true',
                        help='run on a Zen 5 model not in kVerifiedModels')
    parser.add_argument('--interval', type=float, default=10)
    parser.add_argument('--probe', action='store_true', help='Read one interval and print JSON; never write to DB')
    parser.add_argument('--state-directory', type=Path, default=Path('/var/lib/zen5-counters'))
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', args.host) or not 1 <= args.interval <= 60:
        parser.error('Invalid host or interval (1..60 seconds)')
    try:
        url = write_url(args.write_url)
    except ValueError as error:
        parser.error(str(error))
    lock = None
    if not args.probe:
        args.state_directory.mkdir(parents=True, exist_ok=True)
        lock = (args.state_directory / 'collector.lock').open('w')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    groups = open_groups(args.allow_unverified_model)
    stopping = False
    def stop(signum, frame):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        local = None if args.probe else LocalCopy(args.state_directory)
        delivery = Delivery(url)
        before = [g.read() for g in groups]
        previous = time.monotonic()
        cpu_previous = time.process_time()
        online = Path('/sys/devices/system/cpu/online').read_text()
        while not stopping:
            deadline = previous + args.interval
            while not stopping and time.monotonic() < deadline:
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
            if stopping:
                break
            if Path('/sys/devices/system/cpu/online').read_text() != online:
                raise RuntimeError('CPU topology changed; restarting counter discovery')
            after = [g.read() for g in groups]
            now, timestamp = time.monotonic(), time.time_ns()
            # On the two-CCD Ryzen 9 9950X3D2 (linux2, kernels 6.12.0-124 and -264) the L3
            # counters stop after the first interval unless an event on the L3 PMU is enabled
            # again; restarting the groups after each read keeps them counting. The counts
            # the kernel accumulates are kept, so the next delta is unaffected.
            for group in groups:
                if group.name.startswith('l3_'):
                    group.restart()
            items, health = records(groups, before, after, now - previous)
            cpu_now = time.process_time()
            health.update(collector_cpu_percent=100 * (cpu_now - cpu_previous) / (now - previous),
                          pending_batches=len(delivery.queue), delivery_errors_total=delivery.errors,
                          dropped_batches_total=delivery.dropped)
            items.append(('hw_collector', {}, health))
            if args.probe:
                print(json.dumps({'cpu': verify_cpu(args.allow_unverified_model), 'health': health, 'metrics': items}, indent=2))
                if not all(health[key] for key in ('core_complete', 'dram_complete', 'l3_complete')):
                    raise RuntimeError('Counter preflight failed: incomplete or inactive PMUs')
                return
            payload = line_protocol(items, args.host, timestamp)
            local.append(payload)
            delivery.append(payload)
            delivery.flush()
            before, previous, cpu_previous = after, now, cpu_now
    finally:
        for group in groups:
            group.close()
        if lock:
            lock.close()


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
