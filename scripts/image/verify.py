#!/usr/bin/env python3
"""Read back a mounted factory image without starting its services."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit


def verify_lan(root):
    if (root / 'etc/cns-rpi-maintenance.json').exists():
        raise ValueError('LAN image contains maintenance server settings')
    units = root / 'etc/systemd/system'
    if (units / 'timers.target.wants/cns-rpi-maintenance.timer').is_symlink():
        raise ValueError('LAN image enables the maintenance timer')
    for name in ('cns-rpi-firstboot.service', 'ssh.service', 'ssh-hostkeys-generate.service',
                 'NetworkManager.service', 'avahi-daemon.service'):
        if not (units / 'multi-user.target.wants' / name).is_symlink():
            raise ValueError(f'LAN image must enable {name}')
    ssh_socket = units / 'ssh.socket'
    if not ssh_socket.is_symlink() or ssh_socket.readlink() != Path('/dev/null'):
        raise ValueError('LAN image must mask SSH socket activation')
    for name in ('cns-rpi.service', 'cellular-dialup.service', 'ssh.service', 'avahi-daemon.service'):
        gate = (units / f'{name}.d') / '10-cns-provisioned.conf'
        rules = gate.read_text().splitlines()
        if ('After=cns-rpi-firstboot.service' not in rules
                or 'ConditionPathExists=/var/lib/cns-rpi-lan/provisioned' not in rules
                or (name == 'ssh.service'
                    and 'ConditionPathExists=/var/lib/cns-rpi-lan/ssh-enabled' not in rules)):
            raise ValueError('LAN service activation is missing its provisioning gate')
    for file, mode in (('firstboot.py', 0o644), ('lanctl.py', 0o755)):
        if (root / 'usr/local/libexec/cns-rpi-provisioning' / file).stat().st_mode & 0o777 != mode:
            raise ValueError('LAN provisioning file mode mismatch')
    if (root / 'usr/local/libexec/cns-rpi-lanctl').readlink() != Path('cns-rpi-provisioning/lanctl.py'):
        raise ValueError('LAN helper link target mismatch')
    if (root / 'boot/firmware/cns-lan-image').read_bytes() != b'1\n':
        raise ValueError('LAN image boot marker missing or invalid')


def verify_rootfs(root, source_commit, *, mode='server'):
    root = Path(root)
    for name in ('etc/cns-rpi-enrollment.json', 'boot/firmware/cns-provision.json',
                 'var/lib/cns-rpi-maintenance/access.json',
                 'var/lib/cns-rpi-maintenance/enrollment.json',
                 'var/lib/cns-rpi/device_binding.json', 'var/lib/cns-rpi-maintenance/provisioned.json',
                 'var/lib/cns-rpi-lan'):
        if (root / name).exists():
            raise ValueError('factory image contains field identity')
    current = root / 'opt/cns-rpi/current'
    manifest = json.loads((current.resolve().parent / 'manifest.json').read_text())
    if manifest['git_commit'] != source_commit or manifest['platform'] != 'trixie-arm64':
        raise ValueError('installed release does not match source')
    config = root / 'var/lib/cns-rpi/config.json'
    business = json.loads(config.read_text())
    if mode == 'lan':
        verify_lan(root)
        if any(business.get('mqtt', {}).get('auth', {}).values()):
            raise ValueError('LAN image contains MQTT credentials')
        server_url = None
    else:
        server_url = verify_server(root)
    binding = business.get('identity', {}).get('binding_file')
    if binding and (root / binding.lstrip('/')).exists():
        raise ValueError('factory image contains field identity')
    account = next(line.split(':') for line in (root / 'etc/passwd').read_text().splitlines()
                   if line.startswith('dcdw:'))
    if config.stat().st_mode & 0o777 != 0o600 or config.stat().st_uid != int(account[2]):
        raise ValueError('business configuration ownership/mode mismatch')
    password = next(line.split(':')[1] for line in (root / 'etc/shadow').read_text().splitlines()
                    if line.startswith('dcdw:'))
    if not password.startswith(('!', '*')):
        raise ValueError('factory account must have a locked password')
    for line in (root / 'etc/group').read_text().splitlines():
        fields = line.split(':')
        if fields[0] == 'sudo' and 'dcdw' in fields[3].split(','):
            raise ValueError('factory account must not have sudo membership')
    machine_id = root / 'etc/machine-id'
    if machine_id.exists() and machine_id.read_text().strip():
        raise ValueError('factory image contains a machine identity')
    if any((root / 'etc/ssh').glob('ssh_host_*')):
        raise ValueError('factory image contains SSH host keys')
    for link in ('opt/cns-rpi/current', 'opt/cns-rpi/cellular-current',
                 'opt/cns-rpi/maintenance-current', 'usr/local/libexec/cns-rpi-apply-config'):
        path = root / link
        if not path.is_symlink() or path.readlink().is_absolute() or not path.exists():
            raise ValueError('factory release links must resolve inside the image')
    return {'source_commit': source_commit, 'release_version': manifest['version'],
            'platform': manifest['platform'], 'hardware': 'raspberry-pi-5',
            'maintenance_mode': mode, 'server_url': server_url,
            'business_config_sha256': hashlib.sha256(config.read_bytes()).hexdigest(),
            'checks': ['release_source', 'no_field_identity', 'locked_account',
                       'no_sudo_membership', 'relative_release_links', 'config_permissions']
            + (['lan_provisioning', 'boot_marker'] if mode == 'lan' else [])}


def verify_server(root):
    maintenance_path = root / 'etc/cns-rpi-maintenance.json'
    maintenance = json.loads(maintenance_path.read_text())
    if set(maintenance) != {'schema_version', 'server_url', 'business_config'}:
        raise ValueError('maintenance configuration contains unexpected credentials')
    server = urlsplit(maintenance['server_url'])
    if (maintenance['schema_version'] != 1
            or maintenance['business_config'] != '/var/lib/cns-rpi/config.json'
            or server.scheme != 'https' or not server.hostname
            or server.username or server.password or server.query or server.fragment):
        raise ValueError('maintenance configuration values mismatch')
    if maintenance_path.stat().st_mode & 0o777 != 0o644:
        raise ValueError('maintenance configuration mode mismatch')
    return maintenance['server_url']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--source-commit', required=True)
    parser.add_argument('--mode', choices=('server', 'lan'), default='server')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    record = verify_rootfs(args.root, args.source_commit, mode=args.mode)
    args.output.write_text(json.dumps(record, indent=2) + '\n')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, StopIteration):
        sys.exit('Factory image readback failed; inspect the offline image contents.')
