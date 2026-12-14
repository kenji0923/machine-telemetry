import importlib.util
import io
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location('hardware', Path(__file__).resolve().parents[1] /
                                            'collect_hardware.py')
C = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(C)


def group(name, events):
    return types.SimpleNamespace(name=name, cpu=0, events=[None] * events)


class HardwareCollectorTest(unittest.TestCase):
    def fixture(self):
        groups = [group('cpu0', 5), group('amd_umc_0', 2), group('amd_umc_1', 2), group('l3_cpu0', 2)]
        before = [(0, 0, 0, 0, 0, 0, 0), (0, 0, 0, 0), (0, 0, 0, 0), (0, 0, 0, 0)]
        after = [(10_000, 10_000, 100, 200, 400, 20, 10),
                 (10_000, 10_000, 100, 50), (10_000, 10_000, 200, 150),
                 (10_000, 10_000, 200, 40)]
        return groups, before, after

    def test_units_and_cycle_weighted_pipeline(self):
        rows, health = C.records(*self.fixture(), 10)
        metrics = {(name, tuple(tags.values())): fields for name, tags, fields in rows}
        self.assertEqual(metrics['hw_dram', ('total',)]['total_bytes_per_second'], 3200)
        self.assertEqual(metrics['hw_dram', ('total',)]['read_bytes_per_second'], 1920)
        self.assertEqual(metrics['hw_l3', ('total',)]['miss_percent'], 20)
        self.assertEqual(metrics['hw_cpu', ('total',)]['ipc'], 2)
        self.assertEqual(metrics['hw_cpu', ('total',)]['backend_memory_percent'], 25)
        self.assertEqual(metrics['hw_cpu', ('total',)]['backend_cpu_percent'], 25)
        self.assertEqual(health['dram_complete'], 1)

    def test_multiplexed_or_reset_counters_are_missing_not_zero(self):
        groups, before, after = self.fixture()
        after[1] = (10_000, 5_000, 100, 50)
        rows, health = C.records(groups, before, after, 10)
        self.assertEqual(health['dram_complete'], 0)
        self.assertFalse(any(name == 'hw_dram' for name, _, _ in rows))
        self.assertEqual(C.delta((10, 10, 100), (20, 20, 50)), (None, 0))
        self.assertEqual(C.delta((0, 0, 0), (10, 0, 0)), (None, 0))

    def test_minor_multiplexing_is_scaled(self):
        counts, ratio = C.delta((0, 0, 0), (100, 96, 48))
        self.assertEqual(counts, [50])
        self.assertEqual(ratio, 0.96)

    def test_zero_umc_counters_not_reported_as_spare_bandwidth(self):
        groups, before, after = self.fixture()
        after[1] = after[2] = (10_000, 10_000, 0, 0)
        rows, health = C.records(groups, before, after, 10)
        self.assertEqual(health['dram_complete'], 0)
        self.assertFalse(any(name == 'hw_dram' for name, _, _ in rows))

    def test_impossible_pipeline_ratio_is_omitted(self):
        result = C.core_metrics([100, 200, 400, 10, 20], 10)
        self.assertEqual(result['ipc'], 2)
        self.assertNotIn('backend_memory_percent', result)

    def test_different_cpu_weights(self):
        groups, before, after = self.fixture()
        groups.append(group('cpu1', 5))
        before.append((0, 0, 0, 0, 0, 0, 0))
        after.append((10_000, 10_000, 300, 900, 1200, 20, 20))
        rows, _ = C.records(groups, before, after, 10)
        total = next(fields for name, tags, fields in rows if name == 'hw_cpu' and tags['cpu'] == 'total')
        self.assertEqual(total['ipc'], 2.75)
        self.assertEqual(total['backend_memory_percent'], 43.75)

    def test_delivery_preserves_timestamps_and_retries(self):
        delivery = C.Delivery('http://127.0.0.1:1/write?precision=ns', limit=2)
        delivery.append(b'one 1\n')
        delivery.append(b'two 2\n')
        with mock.patch.object(C.urllib.request, 'urlopen', side_effect=OSError('down')):
            delivery.flush()
        self.assertEqual(delivery.errors, 1)
        self.assertEqual(len(delivery.queue), 2)
        delivery.append(b'three 3\n')
        self.assertEqual(delivery.dropped, 1)
        with mock.patch.object(C.urllib.request, 'urlopen', return_value=io.BytesIO()) as send:
            delivery.flush()
            self.assertEqual(send.call_args.args[0].data, b'two 2\nthree 3\n')
        self.assertFalse(delivery.queue)

    def test_bounded_local_rotation(self):
        with tempfile.TemporaryDirectory() as directory:
            local = C.LocalCopy(directory, max_bytes=10, archives=2)
            for i in range(5):
                local.append(f'sample {i}\n'.encode())
            files = list(Path(directory).glob('samples*.influx'))
            self.assertEqual(len(files), 3)
            self.assertEqual(local.path.read_text(), 'sample 4\n')
            self.assertEqual((Path(directory) / 'samples.2.influx').read_text(), 'sample 2\n')

    def test_nan_is_not_emitted_and_rates_are_not_counters(self):
        payload = C.line_protocol([('hw_cpu', {'cpu': 'total'}, {'ipc': 1.5, 'bad': float('nan')})], 'linux0', 123)
        self.assertEqual(payload, b'hw_cpu,host=linux0,os=linux,cpu=total ipc=1.5 123\n')

    def test_write_url_forces_nanoseconds(self):
        self.assertEqual(C.write_url('http://127.0.0.1:8429/write?db=process_history'),
                         'http://127.0.0.1:8429/write?db=process_history&precision=ns')
        self.assertEqual(C.write_url('https://h:8429/write?precision=s&db=x'),
                         'https://h:8429/write?db=x&precision=ns')
        self.assertEqual(C.write_url('http://192.168.1.5:8080/telegraf'),
                         'http://192.168.1.5:8080/telegraf')
        with self.assertRaises(ValueError):
            C.write_url('127.0.0.1:8429/write')

    def test_cpu_check(self):
        def cpuinfo(family, model, vendor='AuthenticAMD'):
            text = (f'vendor_id\t: {vendor}\ncpu family\t: {family}\nmodel\t\t: {model}\n'
                    'model name\t: Test CPU\n\n')
            return mock.patch.object(C.Path, 'read_text', return_value=text)
        with mock.patch.object(C.platform, 'machine', return_value='x86_64'):
            with cpuinfo(26, 68):
                self.assertEqual(C.verify_cpu(), 'Test CPU')
            with cpuinfo(26, 36), self.assertRaises(RuntimeError):
                C.verify_cpu()
            with cpuinfo(26, 36):
                self.assertEqual(C.verify_cpu(allow_unverified=True), 'Test CPU')
            with cpuinfo(25, 97), self.assertRaises(RuntimeError):
                C.verify_cpu(allow_unverified=True)
            with cpuinfo(6, 183, 'GenuineIntel'), self.assertRaises(RuntimeError):
                C.verify_cpu(allow_unverified=True)

    def test_restart_disables_then_enables_the_group(self):
        group = object.__new__(C.CounterGroup)
        group.fds = [7, 8]
        with mock.patch.object(C.fcntl, 'ioctl') as ioctl:
            group.restart()
        self.assertEqual(ioctl.call_args_list, [mock.call(7, 0x2401, 1), mock.call(7, 0x2400, 1)])

    def test_cpu_list(self):
        self.assertEqual(C.cpu_list('0-2,7,10-11\n'), [0, 1, 2, 7, 10, 11])


if __name__ == '__main__':
    unittest.main()
