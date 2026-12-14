import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import backup_process_history as B
import restore_process_backup as R
import install_process_backup as I


class BackupTest(unittest.TestCase):
    def test_directory_identity_comes_from_parent_listing(self):
        config = {'remote': 'drive:Data/SchiffMoment/computer/2026-11-03_Linux0ProcessMonitor'}
        entries = [{'Name': '2026-11-03_Linux0ProcessMonitor', 'IsDir': True, 'ID': 'folder-ID'}]
        with mock.patch.object(B, 'rclone', return_value=json.dumps(entries)) as call:
            self.assertEqual(B.destination_folder(config)['ID'], 'folder-ID')
        self.assertEqual(call.call_args.args[1:], ('lsjson', 'drive:Data/SchiffMoment/computer',
                                                  '--dirs-only', '--max-depth', '1'))

    def test_shared_folder_is_distinct_from_a_shared_drive(self):
        replies = ['[]', json.dumps([{'id': 'folder-ID', 'name': I.EXPECTED_DRIVE}])]
        with mock.patch.object(I, 'rclone', side_effect=replies):
            resolved = I.resolve_root({}, {'root_folder_id': 'folder-ID'})
        self.assertEqual(resolved, {'drive_id': '', 'root_folder_id': 'folder-ID', 'root_kind': 'shared_folder'})

    def test_named_shared_drive_is_pinned_without_rewriting_existing_connection(self):
        replies = [json.dumps([{'id': 'wanted-ID', 'name': I.EXPECTED_DRIVE}])]
        with mock.patch.object(I, 'rclone', side_effect=replies):
            resolved = I.resolve_root({}, {'team_drive': 'different-ID'})
        self.assertEqual(resolved['drive_id'], 'wanted-ID')
        self.assertEqual(resolved['root_folder_id'], 'wanted-ID')

    def test_windows_display_name_maps_to_verified_google_api_name(self):
        replies = [json.dumps([{'id': '0AOjtse63P_XJUk9PVA', 'name': 'FAS/PHYSICS/FanGroup/2025'}])]
        with mock.patch.object(I, 'rclone', side_effect=replies):
            resolved = I.resolve_root({}, {'team_drive': '0AOjtse63P_XJUk9PVA'})
        self.assertEqual(resolved['drive_id'], '0AOjtse63P_XJUk9PVA')
        self.assertEqual(resolved['api_drive_name'], 'FAS/PHYSICS/FanGroup/2025')

    def test_remote_checksum_mismatch_is_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'data.zip'
            path.write_bytes(b'backup')
            config = {'remote': 'example:folder'}
            with mock.patch.object(B, 'rclone', side_effect=['', json.dumps({'Size': 6, 'Hashes': {'md5': 'wrong'}})]):
                with self.assertRaisesRegex(RuntimeError, 'checksum'):
                    B.upload_verified(config, path, 'chunks/data.zip')

    def test_failed_cloud_receipt_preserves_previous_cursor(self):
        with tempfile.TemporaryDirectory() as directory:
            now = int(time.time())
            previous = now - 1200
            config = {'state_directory': directory, 'history_start': previous - 600,
                      'remote': 'example:folder', 'destination_id': 'ID', 'retention_days': 35}
            B.atomic_json(Path(directory) / 'status.json', {'backed_up_until': previous, 'success': True})
            def export(path, *args):
                path.write_bytes(b'archive')
                return {}
            with mock.patch.object(B, 'config_bundle', return_value={'sha256': 'config'}), \
                    mock.patch.object(B, 'destination_folder', return_value={'ID': 'ID', 'IsDir': True}), \
                    mock.patch.object(B, 'export_archive', export), \
                    mock.patch.object(B, 'upload_verified', side_effect=[{'bytes': 7}, RuntimeError('cloud receipt failed')]):
                with self.assertRaisesRegex(RuntimeError, 'cloud receipt'):
                    B.run_backup(config)
            state = json.loads((Path(directory) / 'status.json').read_text())
            self.assertEqual(state['backed_up_until'], previous)
            self.assertFalse(state['success'])

    def test_retention_only_trashes_owned_expired_names(self):
        now = time.time()
        old = f'linux0__{B.stamp(now-61*86400)}__{B.stamp(now-60*86400)}__abcdef123456.zip'
        recent = f'linux0__{B.stamp(now-86400)}__{B.stamp(now-3600)}__abcdef123456.zip'
        files = [{'Name': name, 'Path': name} for name in [old, recent, 'important.zip', 'linux0__invalid.zip']]
        config = {'remote': 'example:folder', 'retention_days': 35}
        with mock.patch.object(B, 'rclone', side_effect=[json.dumps(files), '']) as call:
            self.assertEqual(B.prune(config, now), 1)
        self.assertEqual(call.call_args.args[1:], ('deletefile', 'example:folder/chunks/' + old, '--drive-use-trash=true'))

    def test_restore_rejects_corruption_before_any_http(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'corrupt.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                manifest = {'format': B.FORMAT, 'host': 'linux0', 'files': {
                    'process.native': {'bytes': 3, 'sha256': 'wrong'},
                    'machine.native': {'bytes': 3, 'sha256': 'wrong'}}}
                archive.writestr('manifest.json', json.dumps(manifest))
                archive.writestr('process.native', b'bad')
                archive.writestr('machine.native', b'bad')
            with mock.patch.object(R.urllib.request, 'urlopen') as http:
                with self.assertRaisesRegex(ValueError, 'Checksum'):
                    R.restore([path], {'process': 'http://127.0.0.1:18429', 'machine': 'http://127.0.0.1:18428'})
                http.assert_not_called()


if __name__ == '__main__':
    unittest.main()
