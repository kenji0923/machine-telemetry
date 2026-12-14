import importlib.util
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
try:
    import install_hardware_history as I
finally:
    sys.path.pop(0)


class VerificationTest(unittest.TestCase):
    def test_existing_localhost_datasource_is_accepted(self):
        for host in ['localhost', '127.0.0.1', '[::1]']:
            self.assertTrue(I.local_datasource({'type': 'prometheus', 'url': f'http://{host}:8428'}, 8428))
        for url in ['http://localhost:8429', 'http://example.com:8428', 'http://localhost:8428/other']:
            self.assertFalse(I.local_datasource({'type': 'prometheus', 'url': url}, 8428))

    def query(self, expression, port=8429):
        value = 110 if expression.startswith('timestamp(') else 2 if expression.startswith('count_over_time') else 1
        return [{'value': [112, str(value)]}]

    def test_fresh_data_and_all_dashboard_queries(self):
        with mock.patch.object(I, 'query', self.query), mock.patch.object(I.time, 'time', return_value=112):
            result = I.verify(100, timeout=1)
        self.assertGreater(len(result['dashboard_queries']), 20)

    def test_stale_values_do_not_pass_at_fresh_evaluation_time(self):
        def stale(expression, port=8429):
            return [{'value': [112, '80' if expression.startswith('timestamp(') else '1']}]
        with mock.patch.object(I, 'query', stale), mock.patch.object(I.time, 'monotonic', side_effect=[0, 0, 2]), \
                mock.patch.object(I.time, 'time', return_value=112), mock.patch.object(I.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'No two complete'):
                I.verify(100, timeout=1)


if __name__ == '__main__':
    unittest.main()
