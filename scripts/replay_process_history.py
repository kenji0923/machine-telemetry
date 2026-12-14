#!/usr/bin/env python3
"""Recover process samples from the bounded local copy into the local 30-day database."""
import argparse
import os
from pathlib import Path
import time
import urllib.parse
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=Path('/var/lib/machine-telemetry-process-history'))
    parser.add_argument('--since-hours', type=float, default=24)
    parser.add_argument('--url', default='http://127.0.0.1:8429')
    args = parser.parse_args()
    if not 0 < args.since_hours <= 30 * 24:
        parser.error('--since-hours must be between 0 and 720')
    parsed = urllib.parse.urlparse(args.url)
    if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or parsed.path or parsed.query or parsed.fragment:
        parser.error('--url must be an HTTP URL on 127.0.0.1 without a path')
    cutoff = int((time.time() - args.since_hours * 3600) * 1e9)
    # Telegraf inserts the rotation timestamp before the .influx extension.
    files = sorted(args.directory.glob('samples*.influx'), key=lambda path: path.stat().st_mtime)
    if not files:
        raise RuntimeError('No local samples found')
    pending = bytearray()
    count = 0
    def flush():
        if not pending:
            return
        request = urllib.request.Request(args.url + '/write?db=process_history&precision=ns',
                                         data=bytes(pending), method='POST',
                                         headers={'Content-Type': 'text/plain'})
        with urllib.request.urlopen(request, timeout=30) as response:
            response.read()
        pending.clear()
    for path in files:
        with path.open('rb') as handle:
            # Bound reads to the size at open; collection may keep appending.
            end = os.fstat(handle.fileno()).st_size
            while handle.tell() < end:
                row = handle.readline(end - handle.tell())
                if not row.endswith(b'\n'):
                    break
                if not row.startswith((b'proc_history,', b'proc_history_collector,', b'internal_',
                                       b'hw_cpu,', b'hw_dram,', b'hw_l3,', b'hw_counter,', b'hw_collector,')):
                    continue
                try:
                    timestamp = int(row.rsplit(b' ', 1)[1])
                except ValueError:
                    continue
                if timestamp < cutoff:
                    continue
                pending.extend(row)
                count += 1
                if len(pending) >= 1024 * 1024:
                    flush()
    flush()
    # Historical inserts can otherwise be hidden by previously cached range queries.
    with urllib.request.urlopen(args.url + '/internal/resetRollupResultCache', timeout=30) as response:
        response.read()
    print(f'Replayed {count} lines with original timestamps from {len(files)} files.')


if __name__ == '__main__':
    main()
