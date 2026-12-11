#!/usr/bin/env python3
"""Common code for the two explicitly installed, environment-specific release hooks."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import tempfile
import time
from typing import ClassVar
import uuid


def need(ok, message):
    if not ok:
        raise ValueError(message)


def full(value, size):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{%d}' % size, value) is not None


def load(path, *, private=False):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        s = os.fstat(f.fileno())
        if private:
            need(s.st_uid == os.geteuid() and not s.st_mode & 0o077, 'policy must be owned by the operator and private')
        need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size <= 32768, 'unexpected file: ' + path.name)
        raw = f.read(32769)
    need(len(raw) <= 32768, 'oversized file')
    return json.loads(raw)


def sync_parent(path):
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def clear_pending(path):
    path.unlink()
    sync_parent(path)


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(json.dumps(data, separators=(',', ':')).encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    sync_parent(path)


def run(*args, **kw):
    return subprocess.run(args, check=True, capture_output=True, **kw).stdout


@dataclass(frozen=True)
class ReleaseHost:
    compose: Path
    site: Path
    policy: Path
    runtime: Path
    prefix: str
    env: ClassVar[str]
    lock_name: ClassVar[str]
    probe_timeout: ClassVar[int] = 25

    @property
    def binding_path(self):
        return self.state / f'phase1-{self.env}-writer.json'

    def active_slot(self):
        link = (self.compose / 'active.sock').readlink()
        need(str(link) in ('blue/site.sock', 'green/site.sock'), 'unexpected active socket')
        return link.parts[0]

    def slot_matches(self, reported, actual):
        return reported == actual

    def release_mode(self, sha, pin_epoch):
        # A manifest is required on the incoming release, even when the source was
        # manually approved before this feature existed. Unknown formats fail closed.
        directory = self.compose / 'releases' / sha
        path = directory / 'ops/compose/three-db-release.json'
        need(directory == directory.resolve() and path.parent == path.parent.resolve(), 'invalid release path')
        meta = load(path)
        need(set(meta) == {'data_epoch', 'action'} and type(meta['data_epoch']) is int
             and meta['data_epoch'] > 0 and meta['action'] in ('reuse', 'migration'), 'invalid three-db release manifest')
        return 'reuse' if meta['data_epoch'] == pin_epoch and meta['action'] == 'reuse' else 'migration'

    def eligible_binding(self, owner, batch):
        if not self.binding_path.exists():
            return None
        doc = load(self.binding_path)
        pin = load(self.state / f'phase1-{self.env}-origin.json')
        if not (doc.get('version') == 2 and doc.get('environment') == self.env
                and doc.get('owner') == owner and doc.get('batch') == batch
                and doc.get('enabled') is True and not doc.get('sealing')
                and full(doc.get('operation_id'), 32) and full(doc.get('site_revision'), 40)
                and pin == dict(environment=self.env, owner=owner, batch=doc.get('origin_batch', batch))):
            return None
        return doc

    def retain_maintenance(self, before, after):
        # Retire the outgoing grant too. A later direct route change must not
        # silently resurrect its writer while the operator is migrating data.
        self.health(after, False)
        current = self.container(after['active_slot'], after['active_sha'], running=True)
        run('docker', 'exec', current['Id'], 'python', '-B', '/app/ops/phase1_gate.py', 'hold',
            '--environment', self.env, '--state-dir', '/state', '--site-sha', after['active_sha'],
            '--if-operation', before['prior_operation'])
        self.health(after, False)

    def request(self, path):
        c = HTTPConnection('localhost', timeout=self.probe_timeout)
        c.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        c.sock.settimeout(self.probe_timeout)
        try:
            c.sock.connect(str(self.compose / 'active.sock'))
            c.request('GET', path, headers=self.headers())
            r = c.getresponse()
            need(r.status == 200, 'probe failed, HTTP %d' % r.status)
            return r.read(1024 * 1024)
        finally:
            c.close()

    def health(self, status, writable):
        h = json.loads(self.request('/health'))
        need(h.get('status') == 'ok' and h.get('environment') == self.env
             and self.slot_matches(h.get('active_slot'), status['active_slot']) and h.get('site_revision') == status['active_sha']
             and h.get('maintenance') is (not writable) and h.get('writes_enabled') is writable
             and h.get('mode') == ('three-db-readwrite' if writable else 'maintenance')
             and h.get('writer_slot_active', writable) is True, 'mode or identity mismatch')
        return h

    def container(self, slot, sha, *, running):
        name = self.prefix + slot + '-web-1'
        doc = json.loads(run('docker', 'inspect', name))[0]
        m = {x['Destination']: (Path(x['Source']), x['RW']) for x in doc['Mounts']}
        env = dict(x.split('=', 1) for x in doc['Config']['Env'])
        need(doc['Name'] == '/' + name and env.get('WEB_ENV') == self.env and env.get('SITE_SHA') == sha
             and (not running or doc['State']['Running'])
             and m.get('/app') == (self.compose / 'releases' / sha, False)
             and m.get('/state') == (self.state, True) and m.get('/routing') == (self.compose, False)
             and full(doc.get('Id'), 64) and m.get('/receipt') == (self.compose / 'receipt', False)
             and m.get('/socket') == (self.compose / slot, True)
             and m.get('/credentials') == (self.credentials, False)
             and re.fullmatch(r'[1-9][0-9]*:[1-9][0-9]*', doc['Config']['User']), 'unexpected container')
        return doc

    def wait_for_old_writer(self):
        # The outgoing server drains in-flight requests and background workers
        # as soon as its socket loses the active route. Do not SIGTERM it first.
        deadline = time.monotonic() + 90
        with (self.state / f'phase1-{self.env}-writer.lock').open('rb') as lock:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    need(time.monotonic() < deadline, 'old writer did not drain')
                    time.sleep(.2)

    def assert_drained(self, current):
        ids = run('docker', 'ps', '-q').decode().split()
        need(bool(ids), 'no active containers')
        for c in json.loads(run('docker', 'inspect', *ids)):
            for m in c['Mounts']:
                if m['Type'] == 'tmpfs':
                    continue  # tmpfs has no host source directory, even when writable.
                need(Path(m['Source']).is_absolute(), 'unknown state mount source')
                source = Path(m['Source']).resolve()
                if m['RW'] and (source.is_relative_to(self.state) or self.state.is_relative_to(source)):
                    need(c['Id'] == current, 'another writable state mount exists')
        # Online backup or read-only admin sessions may have readers.
        # A conflicting reader at checkpoint is still rejected by the gate.
        prefix = str(self.state) + '/'
        for fd in Path('/proc').glob('[0-9]*/fd/[0-9]*'):
            try:
                if not os.readlink(fd).startswith(prefix):
                    continue
                flags = (fd.parent.parent / 'fdinfo' / fd.name).read_text().splitlines()
            except FileNotFoundError:
                continue
            access = next(int(x.split()[1], 8) for x in flags if x.startswith('flags:'))
            need(access & os.O_ACCMODE == os.O_RDONLY, 'state still open for writing')

    def transfer(self, before, after, op):
        old = self.container(before['slot'], before['sha'], running=False)
        new = self.container(after['active_slot'], after['active_sha'], running=True)
        current = new['Id']
        self.health(after, False)
        run('docker', 'exec', current, 'python', '-IB', '-c',
            'from pathlib import Path as P; import sys; sys.exit(P("/runner.py").read_bytes()!=P("/app/ops/compose/socket_server.py").read_bytes())')
        self.wait_for_old_writer()
        if old['State']['Running']:
            run('docker', 'stop', '--timeout', '10', old['Id'], timeout=25)
        need(not self.container(before['slot'], before['sha'], running=False)['State']['Running'], 'old slot still running')
        self.assert_drained(current)
        need(self.route() == after, 'route changed during drain')
        folder = self.checkpoints
        folder.mkdir(mode=0o700, exist_ok=True)
        need(folder.resolve() == folder and folder.stat().st_uid == 0 and folder.stat().st_mode & 0o077 == 0,
             'invalid checkpoint directory')
        out = Path(tempfile.mkdtemp(dir=folder, prefix=after['active_sha'][:12] + '-'))
        backup = out / 'data'
        backup.mkdir(mode=0o700)
        user = new['Config']['User']
        os.chown(backup, *map(int, user.split(':')))
        sha, slot = after['active_sha'], after['active_slot']
        args = ['docker', 'run', '--rm', '--pull=never', '-i', '--name', self.prefix + 'handoff-' + op,
                '--label', f'goldbach.{self.env}.handoff=' + op, '--network', 'none', '--read-only', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges', '--user', user, '--tmpfs', '/tmp:rw,nosuid,nodev,mode=1777',
                '-e', 'WEB_ENV=' + self.env, '-e', 'SITE_SHA=' + sha, '-v', f'{self.compose}/releases/{sha}:/app:ro',
                '-v', f'{self.state}:/state:rw', '-v', f'{self.compose}:/routing:ro',
                '-v', f'{self.compose}/{slot}:/socket:ro', '-v', f'{backup}:/backup:rw',
                '--entrypoint', 'python', new['Image'], '-IB', '-', self.env, before['sha'], sha, before['owner'],
                before['batch'], before['prior_operation'], op, slot]
        guest = Path(__file__).with_name('three_db_handoff_guest.py').read_bytes()
        with (out / 'handoff.log').open('xb') as log:
            result = subprocess.run(args, input=guest, stdout=log, stderr=subprocess.STDOUT, check=False)
        opened = self.finish_transfer(out, result.returncode)
        if opened:
            need(self.container(slot, sha, running=True)['Id'] == current, 'active container changed during transfer')
        return opened

    @staticmethod
    def finish_transfer(out, returncode):
        # Keep the independent digest even if the later candidate preflight or open failed.
        receipt, last = None, ''
        with (out / 'handoff.log').open(encoding='utf-8', errors='replace') as log:
            for line in log:
                last = line.rstrip()
                if last.startswith('CHECKPOINT '):
                    point = json.loads(last[len('CHECKPOINT '):])
                    need(receipt is None and full(point.get('manifest_sha256'), 64)
                         and full(point.get('checkpoint'), 32) and type(point.get('files')) is int
                         and point['files'] > 0, 'invalid checkpoint receipt')
                    receipt = point
                    save(out / 'receipt.json', point)
                    print('Verified checkpoint', out, flush=True)
        if returncode:
            raise RuntimeError(f'handoff failed; see {out}/handoff.log')
        if last.startswith('SKIPPED ') and receipt is None:
            print(last)
            return False
        need(last == 'OPENED' and receipt is not None, 'missing verified checkpoint or grant')
        return True

    def stop_helper(self, op):
        # On an interrupted systemd attempt the Docker daemon may outlive its client.
        name = self.prefix + 'handoff-' + op
        ids = run('docker', 'ps', '-aq', '--no-trunc', '--filter', 'name=^/' + name + '$',
                  '--filter', f'label=goldbach.{self.env}.handoff=' + op).decode().split()
        if ids:
            need(len(ids) == 1 and full(ids[0], 64), 'unexpected helper')
            run('docker', 'stop', '--timeout', '10', ids[0])

    def revoke_if_ours(self, after, op):
        w = load(self.binding_path)
        if w.get('enabled') is True and w.get('operation_id') == op:
            now = self.route()
            # Hold is environment-wide. A concurrent operator's distinct grant is fenced by its operation ID.
            web = self.container(now['active_slot'], now['active_sha'], running=True)
            run('docker', 'exec', web['Id'], 'python', '-B', '/app/ops/phase1_gate.py', 'hold',
                '--environment', self.env, '--state-dir', '/state', '--site-sha', now['active_sha'], '--if-operation', op)
            self.health(now, False)
            print('Revoked the unconfirmed grant', flush=True)


@contextmanager
def locked(host):
    with (host.compose / host.lock_name).open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def pin_policy(host, owner, batch, epoch):
    """One-time opt-in. The operator supplies independently approved values."""
    need(full(owner, 40) and full(batch, 32) and type(epoch) is int and epoch > 0, 'invalid approved batch')
    with locked(host):
        status = host.route()
        need(not any(status.get(k) for k in ('hold_sha', 'failed_sha', 'error')), 'publisher is holding this release')
        grant = host.eligible_binding(owner, batch)
        need(grant and grant['site_revision'] == status['active_sha'], 'active site does not match the approved batch')
        host.container(status['active_slot'], status['active_sha'], running=True)
        host.health(status, True)
        policy = dict(environment=host.env, owner=owner, batch=batch, data_epoch=epoch)
        fd = os.open(host.policy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(policy, f)
            f.flush()
            os.fsync(f.fileno())
        sync_parent(host.policy)
        print('Pinned the approved', host.env, 'batch for future releases; the site was not changed.')


def main(host, argv):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    for name in ('capture', 'apply', 'cleanup'):
        actions.add_parser(name)
    pin = actions.add_parser('pin-policy', help='pin a verified batch once, never replace an existing policy')
    pin.add_argument('--owner', required=True)
    pin.add_argument('--batch', required=True)
    pin.add_argument('--data-epoch', type=int, required=True)
    args = parser.parse_args(argv)
    if args.action == 'pin-policy':
        pin_policy(host, args.owner, args.batch, args.data_epoch)
    else:
        execute(args.action, host, os.environ['INVOCATION_ID'])


def cleanup(host, pending):
    if pending.exists():
        grant = load(pending)
        op, after = grant['operation'], grant['route']
        need(full(op, 32) and after['active_slot'] in ('blue', 'green') and full(after['active_sha'], 40),
             'invalid pending operation')
        try:
            host.stop_helper(op)
        finally:
            host.revoke_if_ours(after, op)
        clear_pending(pending)


def execute(action, host, invocation):
    need(action in ('capture', 'apply', 'cleanup') and full(invocation, 32), 'invalid service invocation')
    marker = host.runtime / 'before.json'
    pending = host.compose / f'{host.env}-handoff-pending.json'
    if action == 'capture':
        marker.unlink(missing_ok=True)
    if action in ('cleanup', 'capture') and pending.exists():
        with locked(host):
            cleanup(host, pending)
    if action == 'cleanup':
        return
    if not host.policy.is_file() or (action == 'apply' and not marker.exists()):
        return
    with locked(host):
        if not host.policy.is_file():
            return
        policy = load(host.policy, private=True)
        owner, batch = policy['owner'], policy['batch']
        # The original staging-only install explicitly pinned a v1 batch before epochs existed.
        epoch = policy.get('data_epoch', 1 if host.env == 'staging' else None)
        need(policy['environment'] == host.env and full(owner, 40) and full(batch, 32)
             and type(epoch) is int and epoch > 0, 'invalid handoff policy')
        status = host.route()
        if status.get('hold_sha') or status.get('failed_sha') or status.get('error'):
            return
        binding = host.eligible_binding(owner, batch)
        if not binding:
            return
        if action == 'capture':
            if binding['site_revision'] == status['active_sha']:
                host.health(status, True)
                save(marker, dict(invocation=invocation, slot=status['active_slot'], sha=status['active_sha'],
                                  owner=owner, batch=batch, epoch=epoch, ci_check_id=status.get('ci_check_id'),
                                  prior_operation=binding['operation_id']))
            return
        before = load(marker)
        marker.unlink()  # Attempt at most once per actual deploy; no periodic auto-open.
        if (before['invocation'] != invocation or before['slot'] == status['active_slot']
                or before['sha'] == status['active_sha']):
            return
        need(before['sha'] == status.get('previous_sha'), 'not a direct successor of the previous release')
        if host.env == 'production':
            need(status['ci_check_id'] != before['ci_check_id'], 'production CI receipt did not advance')
        if ((owner, batch, binding['operation_id'], binding['site_revision']) !=
                (before['owner'], before['batch'], before['prior_operation'], before['sha'])):
            return
        try:
            mode = host.release_mode(status['active_sha'], epoch)
        except (OSError, ValueError, TypeError):
            host.retain_maintenance(before, status)
            raise
        if before['epoch'] != epoch or mode != 'reuse':
            host.retain_maintenance(before, status)
            print('Explicit migration or different data epoch; retaining maintenance', flush=True)
            return
        op = uuid.uuid4().hex
        need(not pending.exists(), 'unfinished ' + host.env + ' handoff')
        save(pending, dict(operation=op, route=status))
        try:
            if not host.transfer(before, status, op):
                clear_pending(pending)
                return
            host.health(status, True)
            need(isinstance(json.loads(host.request('/api/tasks?view=compact&limit=1')).get('tasks'), list),
                 'task API unavailable')
            home = host.request('/')
            need(b'<html' in home.lower() and '服务器维护中'.encode() not in home, 'home still in maintenance')
            need(host.route() == status, 'route changed after startup')
            again = host.eligible_binding(owner, batch)
            need(again and again['operation_id'] == op and again['site_revision'] == status['active_sha'],
                 'verified grant no longer current')
        except BaseException:
            cleanup(host, pending)
            raise
        clear_pending(pending)
        print(host.env, 'resumed read/write', before['sha'][:12], '->', status['active_sha'][:12], flush=True)
