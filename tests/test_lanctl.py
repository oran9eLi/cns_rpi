import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request

from scripts.maintenance import lanctl
from scripts.maintenance.install_release import Installer


class ReportingPatchTests(unittest.TestCase):
    def test_merge_preserves_other_device_settings(self):
        current = {'mqtt': {'connection': {'host': 'old', 'port': 1883, 'keepalive': 60}},
                   'serial': {'device': '/dev/ttyS0'}, 'reporting': {'imu_sample_interval_ms': 0}}
        candidate = lanctl.merge_reporting(current, {'mqtt': {'connection': {'host': 'new'}},
                                                      'reporting': {'gnss_batch_interval_ms': 2000}})
        self.assertEqual(candidate, {'mqtt': {'connection': {'host': 'new', 'port': 1883, 'keepalive': 60}},
                                     'serial': {'device': '/dev/ttyS0'},
                                     'reporting': {'imu_sample_interval_ms': 0, 'gnss_batch_interval_ms': 2000}})
        self.assertEqual(current['mqtt']['connection']['host'], 'old')

    def test_only_allowlisted_typed_leaf_fields_are_accepted(self):
        for value in ({'cellular': {'apn': 'different'}}, {'mqtt': {'connection': {'keepalive': 1}}},
                      {'mqtt': {'connection': {'port': True}}}, {'mqtt': {'connection': {'port': 65536}}},
                      {'mqtt': {'connection': {'host': ''}}}, {'mqtt.auth.password': 'x'}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                lanctl.merge_reporting({}, value)

    def test_https_download_redirect_cannot_downgrade_or_carry_userinfo(self):
        handler = lanctl.HttpsRedirect()
        request = Request('https://gitee.com/example/release')
        remote = 'https://foruda.gitee.com/files/test.tar.gz?download=1'
        self.assertEqual(handler.redirect_request(request, None, 302, '', {}, remote).full_url, remote)
        for url in ('http://foruda.gitee.com/file', 'https://user:token@example.com/file'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                handler.redirect_request(request, None, 302, '', {}, url)


class Services:
    def __init__(self):
        self.restarts = []
        self.observations = [False, True]

    def status(self, unit):
        return 'active' if unit == 'cns-rpi.service' else 'inactive'

    def restart(self, unit):
        self.restarts.append(unit)

    def observe(self, unit, executable, seconds):
        return self.observations.pop(0)


class LanMaintenanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.services = Services()
        self.installer = Installer(self.root, self.services)
        app = self.installer.home / 'current'
        (app / 'bin').mkdir(parents=True)
        (app / 'bin/cns_rpi').touch()
        (self.installer.home / 'maintenance-current').mkdir()
        (self.installer.home / 'manifest.json').write_text(json.dumps({'version': '1.0.10', 'git_commit': 'a' * 40}))
        self.installer.config.parent.mkdir(parents=True)
        self.original = {'mqtt': {'auth': {'username': 'lab', 'password': 'original-secret'}},
                         'serial': {'device': '/dev/ttyS0'}}
        self.installer.config.write_text(json.dumps(self.original))
        binding = self.installer.config.with_name('device_binding.json')
        binding.write_text(json.dumps({'schema_version': 1, 'device_type': 'cns_box', 'device_id': 'DCDWCNS100000000001'}))
        self.runtime = self.root / 'run/cns-rpi'
        self.runtime.mkdir(parents=True)
        self.mounts = self.root / 'mounts'
        self.mounts.write_text('')
        self.controller = lanctl.LanMaintenance(self.installer, self.runtime, self.mounts)

    def request(self, operation, **fields):
        return self.controller.handle({'schema_version': 1, 'operation': operation, **fields})

    def run_as_device(self, argv):
        if argv[0].endswith('cns-rpi-apply-config'):
            Path(argv[2]).write_bytes(Path(argv[1]).read_bytes())
        else:
            self.assertEqual(argv[1], '--check-config')
            json.loads(Path(argv[2]).read_text())

    def test_preview_redacts_password_and_preserves_live_file(self):
        payload = {'mqtt': {'auth': {'password': 'new-secret'}}}
        with patch.object(lanctl.shutil, 'chown'), patch.object(lanctl, '_run_as_device', self.run_as_device):
            result = self.request('preview_config', patch=payload)
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual([item['field'] for item in result['changes']], ['mqtt.auth.password'])
        self.assertNotIn('original-secret', json.dumps(result))
        self.assertNotIn('new-secret', json.dumps(result))
        self.assertEqual(json.loads(self.installer.config.read_text()), self.original)
        self.assertEqual(self.services.restarts, [])

    def test_apply_restores_original_when_service_is_unstable(self):
        payload = {'mqtt': {'auth': {'password': 'new-secret'}}}
        with patch.object(lanctl.shutil, 'chown'), patch.object(lanctl, '_run_as_device', self.run_as_device):
            result = self.request('apply_config', patch=payload)
        self.assertEqual(result['status'], 'rolled_back')
        self.assertEqual(json.loads(self.installer.config.read_text()), self.original)
        self.assertEqual(self.services.restarts, ['cns-rpi.service', 'cns-rpi.service'])

    def test_mismatched_target_rejected_before_mutation(self):
        response = self.request('apply_config', expected_device_id='another-box',
                                patch={'mqtt': {'auth': {'password': 'new-secret'}}})
        self.assertEqual(response['status'], 'failed')
        self.assertEqual(response['device_id'], 'DCDWCNS100000000001')
        self.assertEqual(json.loads(self.installer.config.read_text()), self.original)
        self.assertEqual(self.services.restarts, [])

    def test_nonstandard_mounts_are_reported_and_reject_mutation(self):
        for layout, mount, filesystem in (
                ('overlay', self.root, 'overlay'),
                ('separate_config', self.installer.config.parent, 'ext4')):
            with self.subTest(layout=layout):
                self.mounts.write_text(f'device {mount.as_posix()} {filesystem} rw 0 0\n')
                status = self.request('status')
                self.assertEqual((status['status'], status['layout']), ('succeeded', layout))
                response = self.request('apply_config', patch={'mqtt': {'connection': {'host': 'new'}}})
                self.assertEqual((response['status'], response['layout']), ('failed', layout))
        self.assertEqual(self.services.restarts, [])

    def test_wrong_download_checksum_prevents_staging_and_restart(self):
        def download_incorrect_file(url, destination):
            destination.write_bytes(b'incorrect download')

        with patch.object(lanctl, '_download', download_incorrect_file):
            result = self.request('install_app', version='1.0.11', git_commit='a' * 40,
                                  platform='trixie-arm64', artifact_url='https://gitee.com/example/file',
                                  sha256=hashlib.sha256(b'expected download').hexdigest())
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['version'], '1.0.10')
        self.assertFalse((self.installer.home / 'releases').exists())
        self.assertEqual(self.services.restarts, [])


if __name__ == '__main__':
    unittest.main()
