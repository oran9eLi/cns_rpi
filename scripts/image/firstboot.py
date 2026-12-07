#!/usr/bin/env python3
"""Import a Windows-prepared CNS card once, before its services start."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unicodedata
from uuid import uuid4


STATE = 'var/lib/cns-rpi-lan'
CARD = 'boot/firmware/cns-provision.json'
BUSINESS = 'var/lib/cns-rpi/config.json'
PASSWORD_HASH = re.compile(r'\$6\$(?:rounds=[0-9]{4,9}\$)?[./A-Za-z0-9]{1,16}\$[./A-Za-z0-9]{86}')
PUBLIC_KEY = re.compile(r'(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521))[ \t]+([A-Za-z0-9+/]+={0,2})(?:[ \t]+.*)?')


def public_key(value):
    if not isinstance(value, str) or any(c != '\t' and unicodedata.category(c) == 'Cc' for c in value):
        return False
    match = PUBLIC_KEY.fullmatch(value)
    if not match:
        return False
    try:
        wire = base64.b64decode(match[2], validate=True)
    except ValueError:
        return False
    kind = match[1].encode('ascii')
    return wire.startswith(len(kind).to_bytes(4, 'big') + kind) and len(wire) > 4 + len(kind)


def parse_card(data):
    if (not isinstance(data, dict) or type(data.get('schema_version')) is not int
            or data['schema_version'] != 1):
        raise ValueError('unsupported card schema_version')
    hostname = data.get('hostname')
    if not isinstance(hostname, str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', hostname):
        raise ValueError('invalid hostname')
    login = data.get('login')
    if not isinstance(login, dict):
        raise ValueError('missing login configuration')
    username = login.get('username')
    if (not isinstance(username, str) or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', username)
            or username in ('root', 'dcdw')):
        raise ValueError('invalid login username')
    password = login.get('password_hash')
    if not isinstance(password, str) or not PASSWORD_HASH.fullmatch(password):
        raise ValueError('invalid login password_hash')
    ssh = data.get('ssh')
    if not isinstance(ssh, dict) or type(ssh.get('enabled')) is not bool:
        raise ValueError('invalid ssh.enabled')
    keys = ssh.get('authorized_keys', [])
    if (not isinstance(keys, list) or not all(public_key(key) for key in keys)
            or (ssh['enabled'] and not keys)):
        raise ValueError('invalid ssh.authorized_keys')
    wifi = data.get('wifi')
    if wifi is not None:
        if not isinstance(wifi, dict):
            raise ValueError('invalid wifi configuration')
        country, ssid, psk = (wifi.get(field) for field in ('country', 'ssid', 'password'))
        if not isinstance(country, str) or not re.fullmatch('[A-Z]{2}', country):
            raise ValueError('invalid wifi.country')
        if (not isinstance(ssid, str) or not 1 <= len(ssid.encode('utf-8')) <= 32
                or any(unicodedata.category(c) == 'Cc' for c in ssid)):
            raise ValueError('invalid wifi.ssid')
        if not isinstance(psk, str) or not re.fullmatch(r'[ -~]{8,63}|[0-9a-fA-F]{64}', psk):
            raise ValueError('invalid wifi.password')
    return hostname, username, password, ssh['enabled'], keys, wifi, data.get('reporting_patch', {})


def atomic_text(path, value, mode=0o600, owner=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), mode)
            if owner is not None:
                os.fchown(stream.fileno(), *owner)
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def wifi_profile(ssid, password):
    ssid_bytes = ''.join(f'{byte};' for byte in ssid.encode('utf-8'))
    escaped_password = password.replace('\\', '\\\\').replace(' ', r'\s')
    return (
        f'[connection]\nid=cns-wifi\nuuid={uuid4()}\ntype=wifi\ninterface-name=wlan0\n'
        'autoconnect=true\n\n'
        f'[wifi]\nmode=infrastructure\nssid={ssid_bytes}\n\n'
        f'[wifi-security]\nkey-mgmt=wpa-psk\npsk={escaped_password}\n\n'
        '[ipv4]\nmethod=auto\n\n[ipv6]\nmethod=auto\n'
    )


def run(*args, **kwargs):
    try:
        return subprocess.run(args, check=True, capture_output=True, text=True, **kwargs)
    except subprocess.CalledProcessError as exc:
        raise ValueError(f'{Path(args[0]).name} failed ({exc.returncode})') from None


def setup_login(root, username, password_hash, keys):
    import pwd

    try:
        existing = pwd.getpwnam(username)
    except KeyError:
        existing = None
    pending = root / STATE / 'configuring-user'
    if pending.exists():
        if pending.read_text(encoding='utf-8').strip() != username:
            raise ValueError('retry card setup with the original login username')
    elif existing is None:
        atomic_text(pending, username + '\n')
    else:
        raise ValueError('login username already exists')
    if existing is None:
        run('useradd', '--create-home', '--user-group', '--shell', '/bin/bash', '--', username)
        existing = pwd.getpwnam(username)
    if keys:
        ssh_dir = root / existing.pw_dir.lstrip('/') / '.ssh'
        ssh_dir.mkdir(mode=0o700, exist_ok=True)
        os.chown(ssh_dir, existing.pw_uid, existing.pw_gid)
        atomic_text(ssh_dir / 'authorized_keys', '\n'.join(keys) + '\n',
                    owner=(existing.pw_uid, existing.pw_gid))
    atomic_text(root / 'etc/sudoers.d/cns-rpi-lan',
                f'{username} ALL=(root) NOPASSWD: /usr/local/libexec/cns-rpi-lanctl ""\n', 0o440)
    run('chpasswd', '--encrypted', input=f'{username}:{password_hash}\n')


def provision(root=Path('/')):
    root = Path(root)
    card = root / CARD
    ready = root / STATE / 'provisioned'
    if ready.exists():
        card.unlink(missing_ok=True)
        return
    if not card.is_file():
        raise ValueError('cns-provision.json is missing from bootfs')
    hostname, username, password, ssh, keys, wifi, patch = parse_card(
        json.loads(card.read_text(encoding='utf-8'))
    )
    if __package__:
        from scripts.maintenance.lanctl import merge_reporting
    else:
        from lanctl import merge_reporting
    config_path = root / BUSINESS
    current = json.loads(config_path.read_text(encoding='utf-8'))
    config_text = json.dumps(merge_reporting(current, patch), ensure_ascii=False, indent=2) + '\n'
    config_owner = config_path.stat()
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=config_path.parent) as candidate:
        candidate.write(config_text)
        candidate.flush()
        run('/opt/cns-rpi/current/bin/cns_rpi', '--check-config', candidate.name)
    state = root / STATE
    state.mkdir(mode=0o700, exist_ok=True)
    atomic_text(root / 'etc/hostname', hostname + '\n', 0o644)
    hosts = root / 'etc/hosts'
    lines = [line for line in hosts.read_text(encoding='utf-8').splitlines()
             if line.split()[:1] != ['127.0.1.1']]
    atomic_text(hosts, '\n'.join([*lines, f'127.0.1.1\t{hostname}']) + '\n', 0o644)
    run('hostname', hostname)
    regdomain = root / 'etc/modprobe.d/cns-wifi-regdom.conf'
    wifi_connection = root / 'etc/NetworkManager/system-connections/cns-wifi.nmconnection'
    if wifi is not None:
        country = wifi['country']
        atomic_text(regdomain,
                    f'options cfg80211 ieee80211_regdom={country}\n', 0o644)
        run('iw', 'reg', 'set', country)
        run('rfkill', 'unblock', 'wifi')
        atomic_text(wifi_connection, wifi_profile(wifi['ssid'], wifi['password']))
    else:
        wifi_connection.unlink(missing_ok=True)
        regdomain.unlink(missing_ok=True)
    ssh_marker = state / 'ssh-enabled'
    ssh_conf = root / 'etc/ssh/sshd_config.d/00-cns-lan.conf'
    if ssh:
        atomic_text(ssh_conf,
                    'PermitRootLogin no\nPasswordAuthentication no\n'
                    'KbdInteractiveAuthentication no\nAuthenticationMethods publickey\n'
                    f'AllowUsers {username}\n', 0o644)
        atomic_text(ssh_marker, 'enabled\n')
    else:
        ssh_marker.unlink(missing_ok=True)
        ssh_conf.unlink(missing_ok=True)
    atomic_text(config_path, config_text, owner=(config_owner.st_uid, config_owner.st_gid))
    setup_login(root, username, password, keys if ssh else [])
    atomic_text(ready, '1\n')
    (state / 'configuring-user').unlink(missing_ok=True)
    # The completion marker must reach disk before removing the input from the FAT partition.
    os.sync()
    card.unlink()


if __name__ == '__main__':
    try:
        provision()
    except (OSError, ValueError) as error:
        raise SystemExit(f'CNS card setup failed: {error}') from None
