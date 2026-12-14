"""Temporary non-root end-to-end test using the installed Telegraf and VictoriaMetrics binaries."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from verify_process_history import api, verify


def main():
    # /tmp may be tmpfs and therefore cannot exercise physical storage counters.
    with tempfile.TemporaryDirectory(prefix='process-history-test-', dir=ROOT / 'deployment') as folder:
        folder = Path(folder)
        config = (ROOT / 'config/process-history.conf').read_text().replace(
            '/opt/machine-telemetry/collect_processes.py', str(ROOT / 'scripts/collect_processes.py')).replace(
            '/var/lib/machine-telemetry-process-history/samples.influx', str(folder / 'samples.influx')).replace(
            '127.0.0.1:8429', '127.0.0.1:18429').replace('"10s"', '"2s"').replace('${MACHINE_TELEMETRY_NAME}', 'linux0')
        (folder / 'telegraf.conf').write_text(config)
        processes = []
        try:
            with (folder / 'vm.log').open('w') as vm_log, (folder / 'telegraf.log').open('w') as telegraf_log:
                vm = subprocess.Popen(['/usr/local/bin/victoria-metrics-prod',
                    '-storageDataPath=' + str(folder / 'db'), '-httpListenAddr=127.0.0.1:18429',
                    '-retentionPeriod=30d', '-memory.allowedBytes=128MiB',
                    '-search.maxMemoryPerQuery=32MiB', '-search.maxConcurrentRequests=2',
                    '-search.maxWorkersPerQuery=2', '-search.latencyOffset=0s'], stdout=vm_log, stderr=vm_log)
                processes.append(vm)
                for _ in range(30):
                    try:
                        urllib.request.urlopen('http://127.0.0.1:18429/health', timeout=1).close()
                        break
                    except OSError:
                        time.sleep(0.2)
                agent = subprocess.Popen(['/usr/bin/telegraf', '--config', str(folder / 'telegraf.conf')],
                                         stdout=telegraf_log, stderr=telegraf_log)
                processes.append(agent)
                probe = subprocess.Popen([sys.executable, '-c', '''
import ctypes, os, time, sys
ctypes.CDLL(None).prctl(15, b'mt-history-test', 0, 0, 0)
data = bytearray(32 * 1024 * 1024)
time.sleep(5)
with open(sys.argv[1], 'wb', buffering=0) as f:
    f.write(data)
    os.fsync(f.fileno())
    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
with open(sys.argv[1], 'rb', buffering=0) as f:
    f.read()
time.sleep(7)
''', str(folder / 'probe.bin')])
                processes.append(probe)
                probe.wait(timeout=25)
                time.sleep(5)
                receipt = verify('http://127.0.0.1:18429', complete=False, services=False)
                history = {}
                for field in ['rss_bytes', 'write_bytes', 'read_bytes']:
                    expression = f'max_over_time(proc_history_{field}{{pid="{probe.pid}"}}[5m])'
                    values = api('http://127.0.0.1:18429', '/api/v1/query', {'query': expression})['result']
                    assert len(values) == 1, (field, values)
                    history[field] = float(values[0]['value'][1])
                    assert history[field] >= 32 * 1024 * 1024, (field, history[field])
                assert probe.poll() == 0
                assert (folder / 'samples.influx').stat().st_size > 0
                assert ' E! ' not in (folder / 'telegraf.log').read_text(), (folder / 'telegraf.log').read_text()
                receipt['exited_probe'] = {'pid': probe.pid, 'history': history}
                receipt['local_copy_bytes'] = (folder / 'samples.influx').stat().st_size
                (ROOT / 'deployment/process-history-integration.json').write_text(json.dumps(receipt, indent=2) + '\n')
                print(json.dumps({key: value for key, value in receipt.items() if key != 'dashboard_queries'}, indent=2))
                print('Verified dashboard queries:', len(receipt['dashboard_queries']))
        except Exception:
            for name in ['vm.log', 'telegraf.log']:
                if (folder / name).exists():
                    print(name, (folder / name).read_text()[-6000:])
            raise
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)


if __name__ == '__main__':
    main()
