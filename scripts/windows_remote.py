#!/usr/bin/env python3
"""Run an explicit PowerShell script on a named SSH target, without shell quoting."""
import argparse
import base64
from pathlib import Path
import subprocess
import sys


def run(host, script, timeout=120):
    encoded = base64.b64encode(script.encode('utf-16le')).decode('ascii')
    return subprocess.run(
        ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host,
         'powershell.exe -NoProfile -NonInteractive -EncodedCommand ' + encoded],
        capture_output=True, text=True, timeout=timeout)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('host', choices=['gen0', 'gen1', 'micro0', 'micro1'])
    parser.add_argument('script', type=Path)
    parser.add_argument('--timeout', type=int, default=120)
    args = parser.parse_args()
    result = run(args.host, args.script.read_text(), args.timeout)
    print(result.stdout, end='')
    print(result.stderr, end='', file=sys.stderr)
    sys.exit(result.returncode)
