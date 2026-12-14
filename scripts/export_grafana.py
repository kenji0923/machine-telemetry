#!/usr/bin/env python3
"""Read Grafana's SQLite database without changing it or exporting credentials."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=Path('/var/lib/grafana/grafana.db'))
    parser.add_argument('--output', type=Path,
                        default=Path(__file__).resolve().parents[1] / 'deployment/grafana-export')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(args.database.as_uri() + '?mode=ro', uri=True)
    index = []
    for uid, title, raw in connection.execute('select uid,title,data from dashboard'):
        data = json.loads(raw)
        entry = {'uid': uid, 'title': title}
        # Export machine dashboards only. All other dashboards remain an index entry.
        if re.search(r'cpu[_\.]|mem[_\.]|diskio[_\.]|system_uptime|win_cpu|win_mem|'
                     r'inputs\.cpu|CPU|Telegraf|telegraf|マシン|サーバー|サーバ', raw):
            filename = 'dashboard-' + re.sub(r'[^A-Za-z0-9_-]', '_', uid) + '.json'
            (args.output / filename).write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
            entry['file'] = filename
        index.append(entry)
    datasources = [dict(zip(['uid', 'name', 'type', 'url'], row)) for row in
                   connection.execute('select uid,name,type,url from data_source')]
    (args.output / 'index.json').write_text(json.dumps(
        {'dashboards': index, 'datasources': datasources}, ensure_ascii=False, indent=2) + '\n')
    if os.geteuid() == 0 and os.environ.get('SUDO_UID'):
        uid, gid = int(os.environ['SUDO_UID']), int(os.environ['SUDO_GID'])
        for path in [args.output, *args.output.glob('*.json')]:
            os.chown(path, uid, gid)
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
    print(f'Exported dashboard index and machine dashboards to {args.output}')


if __name__ == '__main__':
    main()
