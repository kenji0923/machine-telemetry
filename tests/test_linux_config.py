import sys
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from configure_linux import configure, set_name


class RelayConfigTest(unittest.TestCase):
    SOURCE = '''[agent]
omit_hostname = true
[[outputs.http]]
url = "http://example.invalid"
[[inputs.cpu]]
percpu = true
[[inputs.mem]]
[[inputs.http_listener_v2]]
service_address = "tcp://:8080"
[[inputs.socket_listener]]
service_address = "udp://:8094"
'''

    def test_remote_metrics_are_not_relabelled(self):
        before = tomllib.loads(self.SOURCE)
        after = tomllib.loads(configure(self.SOURCE))
        for name in ('http_listener_v2', 'socket_listener'):
            self.assertEqual(before['inputs'][name], after['inputs'][name])
        self.assertEqual(before['agent'], after['agent'])
        self.assertEqual(before['outputs'], after['outputs'])
        self.assertEqual(after['inputs']['cpu'][0]['tags']['host'],
                         '${MACHINE_TELEMETRY_NAME}')
        self.assertEqual(len(after['inputs']['net']), 1)

    def test_reapplying_does_not_duplicate_inputs(self):
        once = configure(self.SOURCE)
        self.assertEqual(configure(once), once)

    def test_refuses_unmanaged_tags(self):
        with self.assertRaises(ValueError):
            configure(self.SOURCE + '[[inputs.disk]]\n[inputs.disk.tags]\nsite="lab"\n')

    def test_name_edit_preserves_other_environment(self):
        original = 'TELEGRAF_OPTS=--quiet\nMACHINE_TELEMETRY_NAME=old\n'
        changed = set_name(original, 'linux0')
        self.assertIn('TELEGRAF_OPTS=--quiet', changed)
        self.assertEqual(changed.count('MACHINE_TELEMETRY_NAME='), 1)
        self.assertIn('MACHINE_TELEMETRY_NAME=linux0', changed)


if __name__ == '__main__':
    unittest.main()
