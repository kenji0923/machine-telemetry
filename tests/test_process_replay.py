import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location('replay', Path(__file__).resolve().parents[1] /
                                            'scripts/replay_process_history.py')
R = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R)


class ReplayTest(unittest.TestCase):
    def test_hardware_recovery_keeps_original_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            timestamp = time.time_ns() - 30 * 10**9
            hardware = f'hw_dram,host=linux0,controller=total total_bytes_per_second=4096 {timestamp}\n'
            unrelated = f'not_a_monitor,host=linux0 value=9i {timestamp}\n'
            Path(directory, 'samples.1.influx').write_text(hardware + unrelated)
            requests = []
            def send(request, **kwargs):
                requests.append(request)
                return contextlib.closing(io.BytesIO(b''))
            with mock.patch('sys.argv', ['replay', '--directory', directory]), \
                    mock.patch.object(R.urllib.request, 'urlopen', send), contextlib.redirect_stdout(io.StringIO()):
                R.main()
            posted = b''.join(request.data for request in requests if hasattr(request, 'data'))
            self.assertEqual(posted, hardware.encode())

    def test_archives_active_file_original_time_and_partial_tail(self):
        with tempfile.TemporaryDirectory() as directory:
            timestamp = time.time_ns() - 120 * 10**9
            old = timestamp - 48 * 3600 * 10**9
            archive = f'proc_history,host=test,pid=1 rss_bytes=123i {timestamp}\n'
            active = f'proc_history,host=test,pid=2 rss_bytes=456i {timestamp}\n'
            Path(directory, 'samples.2026-11-03-1793730000.influx').write_text(archive)
            Path(directory, 'samples.influx').write_text(
                active + f'proc_history,host=old,pid=3 rss_bytes=1i {old}\n' + 'incomplete')
            requests = []
            def send(request, **kwargs):
                requests.append(request)
                return contextlib.closing(io.BytesIO(b''))
            with mock.patch('sys.argv', ['replay', '--directory', directory]), \
                    mock.patch.object(R.urllib.request, 'urlopen', send), contextlib.redirect_stdout(io.StringIO()):
                R.main()
            posted = b''.join(request.data for request in requests if hasattr(request, 'data'))
            self.assertEqual(posted, (archive + active).encode())
            self.assertTrue(requests[-1].endswith('/internal/resetRollupResultCache'))


if __name__ == '__main__':
    unittest.main()
