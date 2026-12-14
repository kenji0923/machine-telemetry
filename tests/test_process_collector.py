import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location('collector', Path(__file__).resolve().parents[1] /
                                            'scripts/collect_processes.py')
C = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(C)


class ProcessCollectorTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.proc = Path(self.temp.name)
        (self.proc / 'sys/kernel/random').mkdir(parents=True)
        (self.proc / 'sys/kernel/random/boot_id').write_text('boot-A')
        (self.proc / 'stat').write_text('btime 1000\n')
        self.pid = self.proc / '42'
        self.pid.mkdir()
        fields = ['0'] * 50
        fields[0], fields[1], fields[7], fields[9] = 'D', '1', '13', '2'
        fields[11], fields[12], fields[19] = '100', '20', '456'
        (self.pid / 'stat').write_text('42 (a (b),=x) ' + ' '.join(fields))
        (self.pid / 'status').write_text(
            'Uid:\t12345\t12345\t12345\t12345\nVmRSS:\t20 kB\nVmSwap:\t3 kB\n'
            'RssAnon:\t9 kB\nVmSize:\t100 kB\nThreads:\t2\n')
        (self.pid / 'io').write_text('rchar: 123456\nwchar: 789\nread_bytes: 4096\nwrite_bytes: 8192\n')
        (self.pid / 'cmdline').write_text('NEVER_COLLECT_SECRET_TOKEN')

    def test_units_counters_and_no_command_line(self):
        lines, counts = C.collect(self.proc)
        self.assertEqual(counts['recorded'], 1)
        self.assertEqual(counts['io_unreadable'], 0)
        for token in ['rss_bytes=20480i', 'swap_bytes=3072i', 'read_bytes=4096i',
                      'read_chars=123456i', 'major_faults=2i', 'blocked=1i',
                      'instance=boot-A:42:456', 'name=a\\ (b)\\,\\=x']:
            self.assertIn(token, lines[0])
        self.assertNotIn('SECRET', '\n'.join(lines))

    def test_permission_gap_is_exposed_and_not_zero_io(self):
        original = C.read_at
        def restricted(fd, name):
            if name == 'io':
                raise PermissionError()
            return original(fd, name)
        with mock.patch.object(C, 'read_at', restricted):
            lines, counts = C.collect(self.proc)
        self.assertEqual(counts['io_unreadable'], 1)
        self.assertIn('io_available=0i', lines[0])
        self.assertNotIn('read_bytes=', lines[0])

    def test_exit_during_sample_does_not_emit_partial_process(self):
        original = C.read_at
        def exited(fd, name):
            if name == 'io':
                raise ProcessLookupError()
            return original(fd, name)
        with mock.patch.object(C, 'read_at', exited):
            lines, counts = C.collect(self.proc)
        self.assertEqual(counts['recorded'], 0)
        self.assertEqual(counts['exited'], 1)
        self.assertEqual(len(lines), 1)

    def test_pid_reuse_and_reboot_get_new_identity(self):
        first, _ = C.collect(self.proc)
        path = self.pid / 'stat'
        path.write_text(path.read_text().replace('456', '789'))
        second, _ = C.collect(self.proc)
        (self.proc / 'sys/kernel/random/boot_id').write_text('boot-B')
        third, _ = C.collect(self.proc)
        self.assertIn('instance=boot-A:42:456', first[0])
        self.assertIn('instance=boot-A:42:789', second[0])
        self.assertIn('instance=boot-B:42:789', third[0])

    def test_change_during_sample_is_discarded(self):
        original = C.read_at
        calls = 0
        def changed(fd, name):
            nonlocal calls
            raw = original(fd, name)
            if name == 'stat':
                calls += 1
                if calls == 2:
                    return raw.replace('456', '789')
            return raw
        with mock.patch.object(C, 'read_at', changed):
            _, counts = C.collect(self.proc)
        self.assertEqual(counts['recorded'], 0)
        self.assertEqual(counts['exited'], 1)


if __name__ == '__main__':
    unittest.main()
