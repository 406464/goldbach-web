#!/usr/bin/env python3
"""Host-only systemd pre/post hooks for the Goldbach staging dev updater."""
from contextlib import contextmanager
from dataclasses import dataclass
import base64
import fcntl
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid


def need(ok, message):
    if not ok:
        raise ValueError(message)


def full(value, size):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{%d}' % size, value) is not None


def load(path):
    s = path.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size <= 32768, 'unexpected file: ' + path.name)
    return json.loads(path.read_bytes())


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
class Host:
    compose: Path = Path('/var/lib/goldbach-compose')
    site: Path = Path('/srv/goldbach-staging')
    policy: Path = Path('/etc/goldbach-web/staging-three-db.json')
    runtime: Path = Path('/run/goldbach-staging-handoff')
    prefix: str = 'goldbach-'

    @property
    def state(self):
        return self.site / 'database'

    def route(self):
        link = (self.compose / 'active.sock').readlink()
        need(str(link) in ('blue/site.sock', 'green/site.sock'), 'unexpected staging route')
        status = load(self.compose / 'receipt/status.json')
        slot, sha = link.parts[0], status['active_sha']
        need(status['branch'] == 'dev' and status['active_slot'] == slot and full(sha, 40)
             and load(self.compose / ('receipt/' + slot + '.json'))['sha'] == sha, 'invalid staging receipt')
        return status

    def eligible_binding(self, owner, batch):
        doc = load(self.state / 'phase1-staging-writer.json')
        pin = load(self.state / 'phase1-staging-origin.json')
        if not (doc.get('version') == 2 and doc.get('environment') == 'staging'
                and doc.get('owner') == owner and doc.get('batch') == batch
                and doc.get('enabled') is True and not doc.get('sealing')
                and full(doc.get('operation_id'), 32) and full(doc.get('site_revision'), 40)
                and pin == dict(environment='staging', owner=owner, batch=batch)):
            return None
        return doc

    def request(self, path):
        c = HTTPConnection('localhost', timeout=25)
        c.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        c.sock.settimeout(25)
        try:
            c.sock.connect(str(self.compose / 'active.sock'))
            key = (self.site / 'credentials/staging-basic').read_bytes().strip()
            c.request('GET', path, headers={'Authorization': 'Basic ' + base64.b64encode(key).decode(),
                                            'User-Agent': 'Goldbach-HealthBot/1.0'})
            r = c.getresponse()
            need(r.status == 200, 'staging probe failed, HTTP %d' % r.status)
            return r.read(1024 * 1024)
        finally:
            c.close()

    def health(self, status, writable):
        h = json.loads(self.request('/health'))
        need(h.get('status') == 'ok' and h.get('environment') == 'staging'
             and h.get('active_slot') == status['active_slot'] and h.get('site_revision') == status['active_sha']
             and h.get('maintenance') is (not writable) and h.get('writes_enabled') is writable
             and h.get('mode') == ('three-db-readwrite' if writable else 'maintenance')
             and h.get('writer_slot_active', writable) is True, 'staging mode or identity mismatch')
        return h

    def container(self, slot, sha, *, running):
        name = self.prefix + slot + '-web-1'
        doc = json.loads(run('docker', 'inspect', name))[0]
        m = {x['Destination']: (Path(x['Source']), x['RW']) for x in doc['Mounts']}
        env = dict(x.split('=', 1) for x in doc['Config']['Env'])
        need(doc['Name'] == '/' + name and env.get('WEB_ENV') == 'staging' and env.get('SITE_SHA') == sha
             and (not running or doc['State']['Running'])
             and m.get('/app') == (self.compose / 'releases' / sha, False)
             and m.get('/state') == (self.state, True) and m.get('/routing') == (self.compose, False)
             and m.get('/socket') == (self.compose / slot, True)
             and m.get('/credentials') == (self.site / 'credentials', False)
             and re.fullmatch(r'[1-9][0-9]*:[1-9][0-9]*', doc['Config']['User']), 'unexpected staging container')
        return doc

    def wait_for_old_writer(self):
        # The outgoing server drains in-flight requests and background workers
        # as soon as its socket loses the active route. Do not SIGTERM it first.
        deadline = time.monotonic() + 90
        with (self.state / 'phase1-staging-writer.lock').open('rb') as lock:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    need(time.monotonic() < deadline, 'old staging writer did not drain')
                    time.sleep(.2)

    def assert_drained(self, current):
        ids = run('docker', 'ps', '-q').decode().split()
        need(bool(ids), 'no active containers')
        for c in json.loads(run('docker', 'inspect', *ids)):
            for m in c['Mounts']:
                source = Path(m['Source']).resolve()
                if m['RW'] and (source.is_relative_to(self.state) or self.state.is_relative_to(source)):
                    need(c['Id'] == current, 'another writable staging state mount exists')
        # The staging legacy logo job is fenced by systemd while the pin exists.
        # Also detect a non-container process holding an old database or attachment.
        prefix = str(self.state) + '/'
        for fd in Path('/proc').glob('[0-9]*/fd/[0-9]*'):
            try:
                target = os.readlink(fd)
            except FileNotFoundError:
                continue
            need(not target.startswith(prefix), 'staging state file still open')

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
        folder = self.site / 'phase1-auto-checkpoints'
        folder.mkdir(mode=0o700, exist_ok=True)
        need(folder.resolve() == folder and folder.stat().st_uid == 0 and folder.stat().st_mode & 0o077 == 0,
             'invalid staging checkpoint directory')
        out = Path(tempfile.mkdtemp(dir=folder, prefix=after['active_sha'][:12] + '-'))
        backup = out / 'data'
        backup.mkdir(mode=0o700)
        user = new['Config']['User']
        os.chown(backup, *map(int, user.split(':')))
        sha, slot = after['active_sha'], after['active_slot']
        args = ['docker', 'run', '--rm', '-i', '--name', self.prefix + 'handoff-' + op,
                '--label', 'goldbach.staging.handoff=' + op, '--network', 'none', '--read-only', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges', '--user', user, '--tmpfs', '/tmp:rw,nosuid,nodev,mode=1777',
                '-e', 'WEB_ENV=staging', '-e', 'SITE_SHA=' + sha, '-v', f'{self.compose}/releases/{sha}:/app:ro',
                '-v', f'{self.state}:/state:rw', '-v', f'{self.compose}:/routing:ro',
                '-v', f'{self.compose}/{slot}:/socket:ro', '-v', f'{backup}:/backup:rw',
                '--entrypoint', 'python', new['Image'], '-IB', '-', before['sha'], sha, before['owner'],
                before['batch'], before['prior_operation'], op, slot]
        guest = Path(__file__).with_name('staging_handoff_guest.py').read_bytes()
        with (out / 'handoff.log').open('xb') as log:
            try:
                subprocess.run(args, input=guest, stdout=log, stderr=subprocess.STDOUT, check=True)
            except subprocess.CalledProcessError as e:
                raise RuntimeError(f'staging handoff failed; see {out}/handoff.log') from e
        lines = (out / 'handoff.log').read_text().splitlines()
        if lines and lines[-1].startswith('SKIPPED '):
            print(lines[-1])
            return False
        receipt = [json.loads(x.removeprefix('CHECKPOINT ')) for x in lines if x.startswith('CHECKPOINT ')]
        need(lines and lines[-1] == 'OPENED' and len(receipt) == 1 and full(receipt[0]['manifest_sha256'], 64),
             'missing verified staging checkpoint or grant')
        save(out / 'receipt.json', receipt[0])
        print('Verified staging checkpoint', out, flush=True)
        return True

    def stop_helper(self, op):
        # On an interrupted systemd attempt the Docker daemon may outlive its client.
        name = self.prefix + 'handoff-' + op
        ids = run('docker', 'ps', '-aq', '--no-trunc', '--filter', 'name=^/' + name + '$',
                  '--filter', 'label=goldbach.staging.handoff=' + op).decode().split()
        if ids:
            need(len(ids) == 1 and full(ids[0], 64), 'unexpected staging helper')
            run('docker', 'stop', '--timeout', '10', ids[0])

    def revoke_if_ours(self, after, op):
        w = load(self.state / 'phase1-staging-writer.json')
        if w.get('enabled') is True and w.get('operation_id') == op:
            now = self.route()
            need(all(now[k] == after[k] for k in ('active_sha', 'active_slot')), 'route changed; operator review required')
            web = self.container(after['active_slot'], after['active_sha'], running=True)
            run('docker', 'exec', web['Id'], 'python', '-B', '/app/ops/phase1_gate.py', 'hold',
                '--environment', 'staging', '--state-dir', '/state', '--site-sha', after['active_sha'], '--if-operation', op)
            self.health(after, False)
            print('Revoked the unconfirmed staging grant', flush=True)


@contextmanager
def locked(host):
    with (host.compose / 'control.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def cleanup(host, pending):
    if pending.exists():
        grant = load(pending)
        op, after = grant['operation'], grant['route']
        need(full(op, 32) and after['active_slot'] in ('blue', 'green') and full(after['active_sha'], 40),
             'invalid pending staging operation')
        host.stop_helper(op)
        host.revoke_if_ours(after, op)
        clear_pending(pending)


def execute(action, host, invocation):
    need(action in ('capture', 'apply', 'cleanup') and full(invocation, 32), 'invalid service invocation')
    marker = host.runtime / 'before.json'
    pending = host.compose / 'staging-handoff-pending.json'
    if action in ('cleanup', 'capture') and pending.exists():
        with locked(host):
            cleanup(host, pending)
    if action == 'cleanup':
        return
    if action == 'capture':
        marker.unlink(missing_ok=True)
    if not host.policy.is_file() or (action == 'apply' and not marker.exists()):
        return
    policy = load(host.policy)
    owner, batch = policy['owner'], policy['batch']
    need(policy['environment'] == 'staging' and full(owner, 40) and full(batch, 32), 'invalid staging policy')
    with locked(host):
        status = host.route()
        if status.get('hold_sha') or status.get('failed_sha'):
            return
        binding = host.eligible_binding(owner, batch)
        if not binding:
            return
        if action == 'capture':
            if binding['site_revision'] == status['active_sha']:
                host.health(status, True)
                save(marker, dict(invocation=invocation, slot=status['active_slot'], sha=status['active_sha'],
                                  owner=owner, batch=batch, prior_operation=binding['operation_id']))
            return
        before = load(marker)
        marker.unlink()  # Attempt at most once per actual deploy; no periodic auto-open.
        if (before['invocation'] != invocation or before['slot'] == status['active_slot']
                or before['sha'] == status['active_sha']):
            return
        need(before['sha'] == status.get('previous_sha'), 'not a direct successor of the previous staged release')
        if ((owner, batch, binding['operation_id'], binding['site_revision']) !=
                (before['owner'], before['batch'], before['prior_operation'], before['sha'])):
            return
        op = uuid.uuid4().hex
        need(not pending.exists(), 'unfinished staging handoff')
        save(pending, dict(operation=op, route=status))
        try:
            if not host.transfer(before, status, op):
                clear_pending(pending)
                return
            host.health(status, True)
            need(json.loads(host.request('/api/tasks?view=compact&limit=1')).get('tasks') is not None,
                 'staging task API unavailable')
            home = host.request('/')
            need(b'<html' in home.lower() and '服务器维护中'.encode() not in home, 'staging home still in maintenance')
            again = host.eligible_binding(owner, batch)
            need(again and again['operation_id'] == op and again['site_revision'] == status['active_sha'],
                 'verified staging grant no longer current')
        except BaseException:
            cleanup(host, pending)
            raise
        clear_pending(pending)
        print('Staging resumed read/write', before['sha'][:12], '->', status['active_sha'][:12], flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    execute(sys.argv[1], Host(), os.environ['INVOCATION_ID'])
