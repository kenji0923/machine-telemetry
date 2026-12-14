#!/usr/bin/env python3
"""Export bounded crash-related syslog evidence; never change system settings."""
import collections
import datetime
import json
import os
from pathlib import Path
import re

OUTPUT = Path(__file__).resolve().parents[1] / 'deployment/linux0-investigation/privileged-logs.json'
PATTERN = re.compile(r'earlyoom\[|oom-kill|invoked oom-killer|out of memory|killed process|'
                     r'kernel panic|BUG:|soft lockup|hard LOCKUP|blocked for more than|'
                     r'page allocation failure|I/O error|nvme.*(?:timeout|reset|error)|'
                     r'XFS.*(?:error|corrupt|shutdown)|hardware error|mce:', re.I)


def main():
    events = collections.deque(maxlen=1200)
    kernel_before_restart = collections.deque(maxlen=2000)
    final_before_restart = collections.deque(maxlen=200)
    sources = []
    for path in [Path('/var/log/messages-20261101'), Path('/var/log/messages')]:
        if not path.exists():
            continue
        matches = 0
        context = 0
        with path.open(errors='replace') as handle:
            for line in handle:
                line = line.rstrip()
                if PATTERN.search(line):
                    context = 20
                    matches += 1
                if context:
                    events.append(line)
                    context -= 1
                # Current rsyslog output uses ISO timestamps; also support traditional syslog.
                match = re.match(r'(?:2026-11-03T|Nov\s+3\s+)(\d\d:\d\d:\d\d)', line)
                if match and match[1] < '11:44:45':
                    final_before_restart.append(line)
                    if 'kernel:' in line:
                        kernel_before_restart.append(line)
        sources.append({'path': str(path), 'bytes': path.stat().st_size, 'matching_events': matches})
    result = {'exported_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
              'sources': sources, 'events_with_context': list(events),
              'kernel_before_restart': list(kernel_before_restart),
              'final_before_restart': list(final_before_restart)}
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, indent=2) + '\n')
    os.chmod(OUTPUT, 0o600)
    if os.geteuid() == 0 and os.environ.get('SUDO_UID'):
        os.chown(OUTPUT, int(os.environ['SUDO_UID']), int(os.environ['SUDO_GID']))
    print(f'Exported crash-related records to {OUTPUT}')


if __name__ == '__main__':
    main()
