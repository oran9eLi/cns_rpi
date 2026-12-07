#!/usr/bin/python3
"""CNS 树莓派局域网维护入口，供已经授权的 SSH 运维账号调用。"""

from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


APP_UNIT = 'cns-rpi.service'
MAINTENANCE_TIMER = 'cns-rpi-maintenance.timer'
REPORTING_FIELDS = {
    'mqtt': {
        'connection': {'host': str, 'port': int},
        'auth': {'username': str, 'password': str},
        'topics': {'namespace': str},
    },
    'telemetry_publish': {
        'snapshot': {'interval_ms': int}, 'realtime': {'interval_ms': int},
    },
    'reporting': {'runtime_status_interval_ms': int, 'imu_sample_interval_ms': int,
                  'gnss_batch_interval_ms': int},
}
REQUEST_FIELDS = {
    'status': set(),
    'preview_config': {'patch'},
    'apply_config': {'patch'},
    'install_app': {'version', 'git_commit', 'platform', 'artifact_url', 'sha256'},
    'rollback_app': set(),
}


def _leaves(patch, fields, path=()):
    if not isinstance(patch, dict):
        raise ValueError('reporting patch must be an object')
    for name, value in patch.items():
        rule = fields.get(name)
        if rule is None:
            raise ValueError('unsupported reporting field')
        leaf = (*path, name)
        if isinstance(rule, dict):
            yield from _leaves(value, rule, leaf)
            continue
        if type(value) is not rule or (rule is str and '\x00' in value):
            raise ValueError('invalid ' + '.'.join(leaf))
        if leaf == ('mqtt', 'connection', 'host') and (not value or any(c.isspace() for c in value)):
            raise ValueError('invalid mqtt.connection.host')
        if leaf == ('mqtt', 'connection', 'port') and not 1 <= value <= 65535:
            raise ValueError('invalid mqtt.connection.port')
        yield leaf, value


def _merge_with_changes(config, patch):
    merged = deepcopy(config)
    changes = []
    for path, after in _leaves(patch, REPORTING_FIELDS):
        field = '.'.join(path)
        group = merged
        for name in path[:-1]:
            group = group.setdefault(name, {})
            if not isinstance(group, dict):
                raise ValueError('invalid current reporting configuration')
        before = group.get(path[-1])
        if before == after:
            continue
        group[path[-1]] = after
        if field == 'mqtt.auth.password':
            before, after = ('<redacted>' if before else ''), ('<redacted>' if after else '')
        changes.append({'field': field, 'before': before, 'after': after})
    return merged, changes


def merge_reporting(config: dict, patch: dict) -> dict:
    """首启和局域网配置共用上报名单，保留现有配置的其他字段。"""
    return _merge_with_changes(config, patch)[0]


def _https_url(url):
    if not isinstance(url, str) or any(ord(char) <= 32 for char in url):
        raise ValueError('invalid artifact URL')
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError('invalid artifact URL') from None
    if (parts.scheme != 'https' or not parts.hostname or port == 0
            or parts.username is not None or parts.password is not None or parts.fragment):
        raise ValueError('artifact URL must be HTTPS without credentials or fragment')
    return url


class HttpsRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url, destination):
    with build_opener(HttpsRedirect()).open(url, timeout=90) as response, destination.open('wb') as output:
        shutil.copyfileobj(response, output)


def _run_as_device(argv):
    subprocess.run(['/usr/sbin/runuser', '-u', 'dcdw', '--', *argv],
                   check=True, capture_output=True)


class LanMaintenance:
    def __init__(self, installer=None, runtime=Path('/run/cns-rpi'), mounts=Path('/proc/self/mounts')):
        if __package__:
            from . import device_access, install_release, protocol
        else:
            sys.path.insert(0, '/opt/cns-rpi/maintenance-current')
            import device_access
            import install_release
            import protocol

        self.installer = install_release.Installer() if installer is None else installer
        self.device_access = device_access
        self.protocol = protocol
        self.runtime = runtime
        self.mounts = mounts
        self.executable = self.installer.home / 'current/bin/cns_rpi'
        self.config_helper = self.installer.root / 'usr/local/libexec/cns-rpi-apply-config'

    def handle(self, raw):
        inventory = {}
        try:
            if not isinstance(raw, dict) or type(raw.get('schema_version')) is not int or raw['schema_version'] != 1:
                raise ValueError('unsupported request schema')
            operation = raw.get('operation')
            if not isinstance(operation, str) or operation not in REQUEST_FIELDS:
                raise ValueError('unsupported operation')
            if raw.keys() - {'schema_version', 'operation', 'expected_device_id'} - REQUEST_FIELDS[operation]:
                raise ValueError('unsupported request field')

            config_path = '/' + self.installer.config.relative_to(self.installer.root).as_posix()
            device = self.device_access.read_bound_device(self.installer.root, config_path)
            inventory = {'device_id': device, **self._inventory()}
            if raw.get('expected_device_id') is not None:
                if self.protocol.parse_device_id(raw['expected_device_id']) != device:
                    raise ValueError('device ID does not match the selected device')
            result = self._dispatch(operation, raw, inventory['layout'])
            if operation in ('apply_config', 'install_app', 'rollback_app'):
                inventory.update(self._inventory())
        except URLError:
            result = {'status': 'failed', 'error': 'release download failed'}
        except (OSError, subprocess.CalledProcessError, tarfile.TarError):
            result = {'status': 'failed', 'error': 'maintenance operation failed; inspect the Pi'}
        except ValueError as error:
            result = {'status': 'failed', 'error': str(error)}
        return {'schema_version': 1, **inventory, **result}

    def _inventory(self):
        state = self.installer.status()
        app = state['components']['app']
        return {'version': app['current_version'], 'previous_version': app['previous_version'],
                'git_commit': app['git_commit'], 'service': state['services'][APP_UNIT],
                'layout': self._layout()}

    def _layout(self):
        mounted = {fields[1]: fields[2] for line in self.mounts.read_text().splitlines()
                   if len(fields := line.split()) >= 3}
        if mounted.get(self.installer.root.as_posix()) == 'overlay':
            return 'overlay'
        if self.installer.config.parent.as_posix() in mounted:
            return 'separate_config'
        if self.executable.is_file() and (self.installer.home / 'maintenance-current').is_dir():
            return 'package'
        return 'unsupported'

    def _dispatch(self, operation, raw, layout):
        if operation == 'status':
            return {'status': 'succeeded'}
        if layout != 'package':
            raise ValueError(f'operation requires the package deployment layout; detected {layout}')
        if operation != 'preview_config' and self.installer.services.status(MAINTENANCE_TIMER) == 'active':
            raise ValueError('disable the server maintenance timer before LAN changes')
        if operation in ('preview_config', 'apply_config'):
            return self._reporting(raw.get('patch'), operation == 'apply_config')
        if operation == 'rollback_app':
            return self.installer.rollback('app', lambda: False)

        url = _https_url(raw.get('artifact_url'))
        artifact = self.protocol.parse_artifact(raw, url)
        with tempfile.TemporaryDirectory(prefix='cns-lan-release-') as tmp:
            archive = Path(tmp) / 'release.tar.gz'
            _download(artifact.url, archive)
            release = self.installer.stage(archive, artifact)
            return self.installer.apply(release, 'app', lambda: False)

    def _reporting(self, patch, apply):
        if not patch:
            raise ValueError('reporting patch is required')
        snapshot = self.installer.config.read_bytes()
        merged, changes = _merge_with_changes(json.loads(snapshot), patch)
        if not changes:
            return {'status': 'unchanged', 'changes': []}

        content = (json.dumps(merged, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        with self._candidate(content) as candidate:
            try:
                _run_as_device([str(self.executable), '--check-config', str(candidate)])
            except subprocess.CalledProcessError:
                return {'status': 'failed', 'error': 'the installed application rejected the configuration'}
            if not apply:
                return {'status': 'succeeded', 'changes': changes}
            try:
                self._apply_candidate(candidate)
            except (OSError, subprocess.CalledProcessError):
                if self.installer.config.read_bytes() == snapshot:
                    return {'status': 'failed', 'error': 'configuration was not written'}
            else:
                if self._restart_app():
                    return {'status': 'succeeded', 'changes': changes}

        try:
            with self._candidate(snapshot) as previous:
                self._apply_candidate(previous)
            if self._restart_app():
                return {'status': 'rolled_back', 'error': 'application failed; previous configuration restored'}
        except (OSError, subprocess.CalledProcessError):
            pass
        return {'status': 'needs_attention', 'error': 'previous configuration could not be recovered'}

    @contextmanager
    def _candidate(self, content):
        path = self.runtime / ('.config.json.tmp.' + secrets.token_hex(8))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, 'wb') as output:
                output.write(content)
            shutil.chown(path, user='dcdw', group='dcdw')
            yield path
        finally:
            path.unlink(missing_ok=True)

    def _apply_candidate(self, candidate):
        _run_as_device([str(self.config_helper), str(candidate), str(self.installer.config)])

    def _restart_app(self):
        try:
            self.installer.services.restart(APP_UNIT)
            return self.installer.services.observe(APP_UNIT, self.executable, 40)
        except (OSError, subprocess.CalledProcessError):
            return False


def main():
    try:
        if os.geteuid() != 0:
            raise ValueError('the LAN maintenance command must run with sudo')
        result = LanMaintenance().handle(json.load(sys.stdin))
    except ValueError as error:
        result = {'schema_version': 1, 'status': 'failed', 'error': str(error)}
    except ImportError:
        result = {'schema_version': 1, 'status': 'failed', 'layout': 'unsupported',
                  'error': 'the installed package maintenance tools are missing'}
    print(json.dumps(result))
    return 0 if result['status'] in ('succeeded', 'unchanged') else 1


if __name__ == '__main__':
    raise SystemExit(main())
