"""Export live history and prove that it restores into separate temporary databases."""
import datetime as dt
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from backup_process_history import export_archive, hashes
from restore_process_backup import restore


def query(port, expression, end):
    params = urllib.parse.urlencode({'query': expression, 'time': end, 'nocache': 1})
    with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/query?{params}', timeout=30) as response:
        return json.load(response)['data']['result']


def main():
    end = int(time.time()) - 60
    start = end - 540
    archive = ROOT / 'deployment/process-backup-restore-test.zip'
    manifest = export_archive(archive, start, end, 'integration-test')
    checks = [(8429, 18429, 'sum(count_over_time(proc_history_rss_bytes{host="linux0"}[9m]))'),
              (8429, 18429, 'max(max_over_time(proc_history_swap_bytes{host="linux0"}[9m]))'),
              (8428, 18428, 'sum(count_over_time(mem_available{host="linux0"}[9m]))')]
    expected = [query(source, expression, end) for source, _, expression in checks]
    with tempfile.TemporaryDirectory(prefix='process-backup-restore-') as directory:
        folder = Path(directory)
        processes = []
        handles = []
        try:
            for port in [18429, 18428]:
                log = (folder / f'{port}.log').open('w')
                handles.append(log)
                processes.append(subprocess.Popen(['/usr/local/bin/victoria-metrics-prod',
                    '-storageDataPath=' + str(folder / str(port)), '-httpListenAddr=127.0.0.1:' + str(port),
                    '-retentionPeriod=90d', '-dedup.minScrapeInterval=1ms', '-memory.allowedBytes=64MiB',
                    '-search.latencyOffset=0s'], stdout=log, stderr=log))
                for _ in range(50):
                    try:
                        urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=1).close()
                        break
                    except OSError:
                        time.sleep(.1)
            # Re-import twice to exercise overlaps/retries with millisecond deduplication.
            for _ in range(2):
                restore([archive], {'process': 'http://127.0.0.1:18429', 'machine': 'http://127.0.0.1:18428'})
            results = []
            for baseline, (_, destination, expression) in zip(expected, checks):
                actual = query(destination, expression, end)
                assert baseline and actual, (expression, baseline, actual)
                assert baseline[0]['value'] == actual[0]['value'], (expression, baseline, actual)
                results.append({'query': expression, 'expected': baseline[0]['value'], 'restored': actual[0]['value']})
            receipt = {'checked_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'manifest': manifest,
                       'archive_bytes': archive.stat().st_size, 'checksums': hashes(archive),
                       'repeated_import_deduplicated': True, 'query_checks': results}
            (ROOT / 'deployment/process-backup-integration.json').write_text(json.dumps(receipt, indent=2) + '\n')
            print(json.dumps(receipt, indent=2))
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)
            for handle in handles:
                handle.close()


if __name__ == '__main__':
    main()
