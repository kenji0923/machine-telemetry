#!/usr/bin/env python3
"""Keeps the Grafana folder "Computer" in step with grafana/Computer/.

linux0's Grafana reads its dashboards from files: every subdirectory of
/var/lib/grafana/lab-dashboards/org-1 is a folder, and Grafana picks up
changes within a minute. The FanLabAdmin group can write there, so no sudo
is needed. The folder holds:

  basic.json                    the machine metrics of all machines (uid kslhk2w)
  <host>-zen5-counters.json     the Zen 5 hardware counters of <host>, built by
                                linux/zen5/build_dashboard.py for each host in
                                kZen5Hosts (linux0: uid linux0-hardware)
  <host>-process-history.json   the process history of <host>
                                (linux0: uid linux0-process-history)
  labtime.json                  the clock offsets of the lab machines, built by
                                grafana/build_dashboard.py of labtime (uid
                                labtime); labtime is found as ../labtime or
                                ../LinuxSetup/labtime next to this repository,
                                or $LABTIME_REPO, and skipped if missing
  README.md                     shown by Grafana on the folder's page

push writes the repository's files there. A dashboard with the same UID
elsewhere under org-1 is removed, so that it moves into the folder. If a dashboard in
Grafana differs from what was last pushed or pulled (it was edited in
Grafana), push stops; run pull to bring the edit into the repository, or -f
to overwrite it. The digests of what was last pushed or pulled are in
grafana/synced-computer.json.

pull copies the dashboards in the folder back into grafana/Computer/ (not the
generated ones, Zen 5 and labtime: change their build_dashboard.py instead).

Usage: sync_computer.py push|pull [-n] [-f] [[user@]host]
  -n  dry run: show what would change
  -f  push even over dashboards edited in Grafana
  [user@]host  the Grafana machine (default: this machine), over ssh
"""

import argparse
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

kOrg = '/var/lib/grafana/lab-dashboards/org-1'
kFolder = 'Computer'
kRoot = Path(__file__).resolve().parent if '__file__' in globals() else None  # None over ssh
kZen5Hosts = {'linux0': 'linux0-hardware', 'linux2': 'linux2-zen5-counters'}  # host: dashboard UID
kMainDatasource = 'dfdmpri8s8miob'  # the main VictoriaMetrics in Grafana
kSynced = 'synced-computer.json'  # digests of the dashboards as last pushed or pulled


def LoadSynced():
    path = kRoot / kSynced
    return json.loads(path.read_text()) if path.exists() else {}


def SaveSynced(synced):
    (kRoot / kSynced).write_text(json.dumps(dict(sorted(synced.items())), indent=2) + '\n')


def LabtimeRepository():
    """The labtime checkout with grafana/build_dashboard.py, or None."""
    candidates = [Path(os.environ['LABTIME_REPO'])] if os.environ.get('LABTIME_REPO') else []
    candidates += [kRoot.parent.parent / 'labtime', kRoot.parent.parent / 'LinuxSetup' / 'labtime']
    for path in candidates:
        if (path / 'grafana' / 'build_dashboard.py').exists():
            return path
    return None


def LabtimeDashboards():
    repository = LabtimeRepository()
    if repository is None:
        print('labtime not found (set LABTIME_REPO): labtime.json left as it is', file=sys.stderr)
        return {}
    spec = importlib.util.spec_from_file_location(
        'labtime_dashboard', repository / 'grafana' / 'build_dashboard.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    dashboard = module.build(kMainDatasource, uid='labtime', title='labtime',
                             match='site="laserlab"', strip='laserlab',
                             links=[('basic', '/d/kslhk2w')])
    spec_part = {k: v for k, v in dashboard.items() if k not in ('id', 'uid', 'version')}
    return {'labtime.json': {'apiVersion': 'dashboard.grafana.app/v1', 'kind': 'Dashboard',
                             'metadata': {'name': 'labtime'}, 'spec': spec_part}}


def GeneratedDashboards():
    files = Zen5Dashboards()
    files.update(LabtimeDashboards())
    return files


def Zen5Dashboards():
    spec = importlib.util.spec_from_file_location(
        'zen5_dashboard', kRoot.parent / 'linux/zen5/build_dashboard.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    files = {}
    for host, uid in kZen5Hosts.items():
        dashboard = module.build(kMainDatasource, uid=uid, title=f'{host}-zen5-counters',
                                 links=[('basic', '/d/kslhk2w')], host=host)
        spec_part = {k: v for k, v in dashboard.items() if k not in ('id', 'uid', 'version')}
        files[f'{host}-zen5-counters.json'] = {
            'apiVersion': 'dashboard.grafana.app/v1', 'kind': 'Dashboard',
            'metadata': {'name': uid}, 'spec': spec_part}
    return files


def RepositoryTexts():
    return {path.name: path.read_text() for path in sorted((kRoot / kFolder).glob('*.md'))}


def RepositoryFiles():
    files = {path.name: json.loads(path.read_text())
             for path in sorted((kRoot / kFolder).glob('*.json'))}
    files.update(GeneratedDashboards())
    return files


# --- The part below runs where Grafana is (this machine or over ssh). ---

def Uid(document):
    return document.get('metadata', {}).get('name')


def Comparable(document):
    return json.dumps(document, sort_keys=True)


def Digest(document):
    return hashlib.sha256(Comparable(document).encode()).hexdigest()


def Remote(request):
    """Applies a push or reads the folder for a pull; returns a report."""
    org = request['org']
    folder = os.path.join(org, request['folder'])
    if not os.path.isdir(org) or not os.access(org, os.W_OK):
        raise SystemExit(f'{org} is missing or not writable by {os.environ.get("USER")}')
    live = {}
    for directory, _, names in os.walk(org):
        for name in names:
            if name.endswith('.json'):
                path = os.path.join(directory, name)
                try:
                    with open(path) as f:
                        live[path] = json.load(f)
                except (OSError, ValueError):
                    pass
    texts = {}
    if os.path.isdir(folder):
        for name in os.listdir(folder):
            if name.endswith('.md'):
                with open(os.path.join(folder, name)) as f:
                    texts[name] = f.read()
    if request['action'] == 'pull':
        return {'files': {os.path.basename(path): document for path, document in live.items()
                          if os.path.dirname(path) == folder}, 'texts': texts}
    by_uid = {}
    for path, document in live.items():
        by_uid.setdefault(Uid(document), []).append(path)
    report, conflicts, writes, removals = [], [], {}, []
    for name, document in request['files'].items():
        target = os.path.join(folder, name)
        if name == '_folder.json':
            others = [target] if target in live else []
        else:
            others = by_uid.get(Uid(document), [])
        current = None
        for path in others:
            if path == target:
                current = live[path]
            else:
                removals.append(path)
                current = current or live[path]
        if current is not None and Comparable(current) == Comparable(document):
            if others == [target]:
                report.append(f'unchanged  {name}')
                continue
        elif (current is not None and others == [target] and not request['generated'].get(name)
              and Digest(current) != request['synced'].get(name)):
            # Grafana holds something other than what was last pushed or pulled.
            conflicts.append(name)
        writes[target] = document
        report.append(f'{"update" if target in live else "create"}     {name}'
                      + ''.join(f' (moved from {os.path.relpath(p, org)})' for p in others if p != target))
    if conflicts and not request['force']:
        raise SystemExit('Edited in Grafana, not in the repository: ' + ', '.join(conflicts)
                         + '\nRun pull to keep the edits, or push -f to overwrite them.')
    for name, text in request.get('texts', {}).items():
        if texts.get(name) == text:
            report.append(f'unchanged  {name}')
        else:  # Grafana shows the README but does not edit it
            report.append(f'{"update" if name in texts else "create"}     {name}')
            writes[os.path.join(folder, name)] = text
    if not request['dry']:
        os.makedirs(folder, exist_ok=True)
        for path, document in writes.items():
            text = document if isinstance(document, str) else \
                json.dumps(document, indent=2, ensure_ascii=False) + '\n'
            if os.path.exists(path):
                with open(path, 'r+') as f:  # keep the owner and ACL
                    f.seek(0)
                    f.write(text)
                    f.truncate()
            else:
                with open(path, 'w') as f:
                    f.write(text)
        for path in removals:
            os.remove(path)
    return {'report': report + [f'remove     {os.path.relpath(p, org)}' for p in removals]}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('action', choices=['push', 'pull'])
    parser.add_argument('-n', dest='dry', action='store_true')
    parser.add_argument('-f', dest='force', action='store_true')
    parser.add_argument('host', nargs='?')
    args = parser.parse_args()
    request = {'action': args.action, 'org': kOrg, 'folder': kFolder,
               'dry': args.dry, 'force': args.force, 'files': {}, 'generated': {},
               'synced': LoadSynced()}
    if args.action == 'push':
        request['files'] = RepositoryFiles()
        request['generated'] = {name: True for name in GeneratedDashboards()}
        request['texts'] = RepositoryTexts()
    if args.host:
        source = Path(__file__).read_text()
        program = source + '\nprint(json.dumps(Remote(json.loads(base64.b64decode(sys.stdin.read())))))\n'
        program = program.replace("\nif __name__ == '__main__':\n    main()\n", '\n')
        result = subprocess.run(
            ['ssh', '-o', 'ConnectTimeout=10', args.host,
             'python3 -I -c "import base64,sys; exec(base64.b64decode(sys.argv[1]))" '
             + base64.b64encode(program.encode()).decode()],
            input=base64.b64encode(json.dumps(request).encode()).decode(),
            capture_output=True, text=True)
        if result.returncode:
            raise SystemExit(result.stderr.strip() or f'ssh failed ({result.returncode})')
        report = json.loads(result.stdout)
    else:
        report = Remote(request)
    if args.action == 'pull':
        generated = set(GeneratedDashboards())
        synced = dict(request['synced'])
        for name, text in sorted(report.get('texts', {}).items()):
            path = kRoot / kFolder / name
            if path.exists() and path.read_text() == text:
                print(f'unchanged  {name}')
                continue
            print(f'{"update" if path.exists() else "create"}     {name}'
                  + (' (dry run)' if args.dry else ''))
            if not args.dry:
                path.write_text(text)
        for name, document in sorted(report['files'].items()):
            if name in generated:
                print(f'skip       {name} (generated)')
                continue
            path = kRoot / kFolder / name
            text = json.dumps(document, indent=2, ensure_ascii=False) + '\n'
            synced[name] = Digest(document)
            if path.exists() and path.read_text() == text:
                print(f'unchanged  {name}')
                continue
            print(f'{"update" if path.exists() else "create"}     {name}'
                  + (' (dry run)' if args.dry else ''))
            if not args.dry:
                path.write_text(text)
        if not args.dry:
            SaveSynced(synced)
    else:
        for line in report['report']:
            print(line + (' (dry run)' if args.dry and not line.startswith('unchanged') else ''))
        if not args.dry:
            SaveSynced({name: Digest(document) for name, document in request['files'].items()})


if __name__ == '__main__':
    main()
