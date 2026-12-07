import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.image import firstboot


class FirstBootTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.seed = self.root / 'boot/firmware/cns-provision.json'
        self.seed.parent.mkdir(parents=True)
        self.done = self.root / 'var/lib/cns-rpi-lan/provisioned'

    def test_bad_card_remains_on_boot_volume_and_never_completes(self):
        self.seed.write_text(json.dumps({'schema_version': 1, 'hostname': 'bad host'}))
        with self.assertRaisesRegex(ValueError, 'hostname'):
            firstboot.provision(self.root)
        self.assertTrue(self.seed.exists())
        self.assertFalse(self.done.exists())

    def test_completed_setup_removes_residual_card_without_reapplying(self):
        self.done.parent.mkdir(parents=True)
        self.done.touch()
        self.seed.write_text('old credential-bearing card setup')
        firstboot.provision(self.root)
        self.assertFalse(self.seed.exists())
        self.assertTrue(self.done.exists())

    @unittest.skipUnless(os.name == 'posix', 'requires Linux file ownership and modes')
    def test_valid_card_applies_settings_before_marking_success_and_removes_card(self):
        config = self.root / firstboot.BUSINESS
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({
            'mqtt': {'connection': {'host': 'old', 'port': 1883}},
            'identity': {'binding_file': 'field.json'},
        }))
        hosts = self.root / 'etc/hosts'
        hosts.parent.mkdir()
        hosts.write_text('127.0.0.1 localhost\n127.0.1.1 raspberrypi\n')
        public = b'\0\0\0\x0bssh-ed25519\0\0\0\x20' + bytes(range(32))
        key = 'ssh-ed25519 ' + base64.b64encode(public).decode()
        password_hash = '$6$salt$' + 'a' * 86
        self.seed.write_text(json.dumps({
            'schema_version': 1,
            'hostname': 'cns-pi-07',
            'login': {'username': 'operator', 'password_hash': password_hash},
            'wifi': {'country': 'CN', 'ssid': 'CNS-Lab', 'password': 'testsecret'},
            'ssh': {'enabled': True, 'authorized_keys': [key]},
            'reporting_patch': {'mqtt': {'connection': {'host': 'broker.local'}}},
        }))

        def native_boundary(*args):
            if '--check-config' in args:
                candidate = json.loads(Path(args[-1]).read_text())
                self.assertEqual(candidate['mqtt']['connection']['host'], 'broker.local')
                self.assertFalse(self.done.exists())

        with (patch.object(firstboot, 'run', side_effect=native_boundary) as run,
              patch.object(firstboot, 'setup_login') as login,
              patch.object(firstboot.os, 'sync') as sync):
            firstboot.provision(self.root)
        login.assert_called_once_with(self.root, 'operator', password_hash, [key])
        run.assert_any_call('iw', 'reg', 'set', 'CN')
        sync.assert_called_once()
        self.assertTrue(self.done.is_file())
        self.assertFalse(self.seed.exists())
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(config.read_text()), {
            'mqtt': {'connection': {'host': 'broker.local', 'port': 1883}},
            'identity': {'binding_file': 'field.json'},
        })
        self.assertIn('127.0.1.1\tcns-pi-07', hosts.read_text())
        ssh_rules = (self.root / 'etc/ssh/sshd_config.d/00-cns-lan.conf').read_text()
        self.assertIn('PasswordAuthentication no', ssh_rules)
        self.assertIn('AllowUsers operator', ssh_rules)
        self.assertTrue((self.done.parent / 'ssh-enabled').exists())

    def test_wifi_profile_preserves_ssid_bytes_and_escapes_secret(self):
        profile = firstboot.wifi_profile('Lab; test', r' pass\word')
        self.assertIn('ssid=76;97;98;59;32;116;101;115;116;', profile)
        self.assertIn(r'psk=\spass\\word', profile)


if __name__ == '__main__':
    unittest.main()
