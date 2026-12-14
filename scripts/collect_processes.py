#!/usr/bin/env python3
"""Emit cheap per-process /proc counters in Influx line protocol (no cmdlines)."""
import argparse
import datetime
import os
from pathlib import Path
import pwd
import re
import time


def tag(value):
    # Line breaks are legal in Linux comm names, but not in line protocol.
    return re.sub(r'[\x00-\x1f\x7f]', '?', str(value)).replace('\\', '\\\\').replace(
        ' ', '\\ ').replace(',', '\\,').replace('=', '\\=')


def line(measurement, tags, fields, timestamp):
    labels = ','.join(f'{key}={tag(value)}' for key, value in tags.items())
    values = ','.join(f'{key}={value}i' if isinstance(value, int) else f'{key}={value:.6f}'
                      for key, value in fields.items())
    return f'{measurement},{labels} {values} {timestamp}'


def parse_stat(raw):
    # comm can contain spaces and parentheses; fields after the last ')' are numeric/state.
    end = raw.rindex(')')
    fields = raw[end + 2:].split()
    return {'name': raw[raw.index('(') + 1:end], 'state': fields[0],
            'ppid': int(fields[1]), 'minor_faults': int(fields[7]),
            'major_faults': int(fields[9]), 'cpu_ticks': int(fields[11]) + int(fields[12]),
            'start_ticks': int(fields[19])}


def read_at(directory_fd, name):
    fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC, dir_fd=directory_fd)
    with os.fdopen(fd, encoding='utf-8', errors='replace') as handle:
        return handle.read()


def collect(proc=Path('/proc'), host='linux0'):
    started = time.monotonic()
    timestamp = time.time_ns()
    boot = (proc / 'sys/kernel/random/boot_id').read_text().strip()
    boot_time = next(int(row.split()[1]) for row in (proc / 'stat').read_text().splitlines()
                     if row.startswith('btime '))
    ticks = os.sysconf('SC_CLK_TCK')
    users = {}
    counts = dict(scanned=0, recorded=0, io_unreadable=0, unreadable=0,
                  exited=0, kernel_or_zombie=0)
    output = []
    for path in proc.iterdir():
        if not path.name.isdecimal():
            continue
        counts['scanned'] += 1
        directory_fd = None
        try:
            # Holding this descriptor prevents reads from switching to a reused PID.
            directory_fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            stat = parse_stat(read_at(directory_fd, 'stat'))
            status = dict(row.split(':', 1) for row in read_at(directory_fd, 'status').splitlines()
                          if ':' in row)
            if 'VmRSS' not in status:
                counts['kernel_or_zombie'] += 1
                continue
            uid = int(status['Uid'].split()[0])
            if uid not in users:
                try:
                    users[uid] = pwd.getpwuid(uid).pw_name
                except KeyError:
                    users[uid] = str(uid)
            fields = {name: int(status[source].split()[0]) * 1024
                      for name, source in [('rss_bytes', 'VmRSS'), ('swap_bytes', 'VmSwap'),
                                           ('anon_bytes', 'RssAnon'), ('virtual_bytes', 'VmSize')]
                      if source in status}
            fields.update(cpu_seconds=stat['cpu_ticks'] / ticks,
                          minor_faults=stat['minor_faults'], major_faults=stat['major_faults'],
                          threads=int(status['Threads']), blocked=int(stat['state'] == 'D'),
                          parent_pid=stat['ppid'], start_time_seconds=boot_time + stat['start_ticks'] / ticks)
            try:
                io = dict(row.split(':', 1) for row in read_at(directory_fd, 'io').splitlines())
                fields.update({dest: int(io[source]) for dest, source in [
                    ('read_bytes', 'read_bytes'), ('write_bytes', 'write_bytes'),
                    ('read_chars', 'rchar'), ('write_chars', 'wchar')]})
                fields['io_available'] = 1
            except PermissionError:
                fields['io_available'] = 0
            after = parse_stat(read_at(directory_fd, 'stat'))
            if after['start_ticks'] != stat['start_ticks'] or after['name'] != stat['name']:
                counts['exited'] += 1
                continue
            labels = {'host': host, 'name': stat['name'], 'user': users[uid], 'uid': uid,
                      'pid': path.name, 'instance': f'{boot}:{path.name}:{stat["start_ticks"]}',
                      'started': datetime.datetime.fromtimestamp(fields['start_time_seconds'],
                          datetime.timezone.utc).isoformat(timespec='milliseconds')}
            output.append(line('proc_history', labels, fields, timestamp))
            counts['recorded'] += 1
            counts['io_unreadable'] += 1 - fields['io_available']
        except (FileNotFoundError, ProcessLookupError):
            counts['exited'] += 1
        except PermissionError:
            counts['unreadable'] += 1
        finally:
            if directory_fd is not None:
                os.close(directory_fd)
    counts['duration_seconds'] = time.monotonic() - started
    output.append(line('proc_history_collector', {'host': host}, counts, timestamp))
    return output, counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default=os.environ.get('MACHINE_TELEMETRY_NAME', 'linux0'))
    parser.add_argument('--require-complete-io', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', args.host):
        parser.error('Invalid machine name')
    output, counts = collect(host=args.host)
    print('\n'.join(output))
    if args.require_complete_io and (counts['unreadable'] or counts['io_unreadable'] or not counts['recorded']):
        raise SystemExit('Incomplete process coverage: ' + str(counts))


if __name__ == '__main__':
    main()
