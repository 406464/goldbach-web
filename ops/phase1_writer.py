"""Durable, single-writer binding for the verified phase-one working set."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time


def atomic_json(path, data):
    # Both the file and its directory must be durable before reporting success.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(json.dumps(data, sort_keys=True).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def writer_path(state, env):
    return state / f'phase1-{env}-writer.json'


def pin_path(state, env):
    return state / f'phase1-{env}-origin.json'


def pin(doc):
    return {key: doc[key] for key in ('owner', 'batch', 'environment')}


def owns_socket(path, own):
    try:
        link = os.lstat(path)
        return (stat.S_ISLNK(link.st_mode) and os.path.samestat(os.stat(path), own)
                and os.path.samestat(link, os.lstat(path)))
    except OSError:
        return False


def read_binding(path, env):
    item = path.lstat()
    if not stat.S_ISREG(item.st_mode) or item.st_nlink != 1 or item.st_size > 16384:
        raise ValueError('Invalid writer binding file')
    doc = json.loads(path.read_bytes())
    if (doc['version'] != 2 or doc['environment'] != env or type(doc['enabled']) is not bool
            or not re.fullmatch('[a-f0-9]{40}', doc['owner'])
            or not re.fullmatch('[a-f0-9]{40}', doc['site_revision'])
            or not re.fullmatch('[a-f0-9]{32}', doc['batch'])):
        raise ValueError('Invalid writer binding')
    if json.loads(pin_path(path.parent, env).read_bytes()) != pin(doc):
        raise ValueError('Writer origin mismatch')
    return doc


def working_root(state, doc):
    owner = state / ('phase1-' + doc['environment'] + '-' + doc['owner'])
    root = owner / doc['batch']
    for directory in (owner, root, root / 'work', root / 'catalogue'):
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise ValueError('Invalid working set directory')
    return root


def key_digest(state):
    key = state / 'ip-count.key'
    if not stat.S_ISREG(key.lstat().st_mode) or key.stat().st_size != 32:
        raise ValueError('需要状态目录下原有的 32 字节 ip-count.key')
    return hashlib.sha256(key.read_bytes()).hexdigest()


def file_identity(root, doc):
    # SQLite updates size and time on every checkpoint. Only the data files
    # may change in place. The graph, metadata and catalogue stay frozen.
    identity = []
    for name in sorted(doc['hashes']):
        if Path(name).parent not in (Path('work'), Path('catalogue')):
            raise ValueError('Invalid pinned file')
        path = root / name
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Invalid working set file')
        identity.append((info.st_dev, info.st_ino))
        if name not in ('work/goldbach.sqlite3', 'work/activity.sqlite3'):
            identity.append((info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return identity


def validate_writer(state, doc):
    from web.desk.three_db_lifecycle import Lifecycle, _connect

    if __package__:
        from .phase1_assets import validate_assets
    else:
        from phase1_assets import validate_assets
    root = working_root(state, doc)
    saved = json.loads((root / 'approval.json').read_bytes())
    if (saved['hashes'] != doc['hashes'] or saved['batch'] != doc['batch']
            or saved['environment'] != doc['environment'] or saved['site_revision'] != doc['owner']
            or saved['key_hash'] != doc['key_hash'] or key_digest(state) != doc['key_hash']):
        raise ValueError('Writer receipt mismatch')
    if not {'work/goldbach.sqlite3', 'work/activity.sqlite3', 'work/workspace.json',
            'work/fact-graph.sqlite', 'catalogue/revision', 'catalogue/gaps.json',
            'catalogue/history.json', 'catalogue/problems.json'} <= doc['hashes'].keys():
        raise ValueError('Incomplete approval')
    if doc['environment'] != 'local' and not {
            'catalogue/openings.json', 'catalogue/verified-imports.json',
            'catalogue/proof-base-revision', 'catalogue/dependency-overlay.json'} <= doc['hashes'].keys():
        raise ValueError('Incomplete production catalogue')
    identity = file_identity(root, doc)
    for name, expected in doc['hashes'].items():
        if name in ('work/goldbach.sqlite3', 'work/activity.sqlite3'):
            continue
        if Path(name).parent not in (Path('work'), Path('catalogue')):
            raise ValueError('Invalid pinned file')
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise ValueError('Pinned file changed')
    work = root / 'work'
    lifecycle = Lifecycle(work)
    if lifecycle._workspace != json.loads((work / 'workspace.json').read_bytes())['workspace_id']:
        raise ValueError('Working pair identity mismatch')
    for file in (lifecycle.core_path, lifecycle.activity_path):
        with closing(_connect(file)) as db:
            if (db.execute('PRAGMA quick_check').fetchone()[0] != 'ok'
                    or db.execute('PRAGMA foreign_key_check').fetchone() is not None):
                raise ValueError('Writer database integrity failure')
    validate_assets(doc['environment'], state, work, root / 'catalogue')
    if file_identity(root, doc) != identity:
        raise ValueError('Working pair replaced during validation')
    return root, identity


@contextmanager
def writer_lock(state, env, *, wait=0):
    with (state / f'phase1-{env}-writer.lock').open('a') as stream:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError('写进程仍在运行，请检查在途请求和后台任务')
                time.sleep(0.1)
        yield


class Writer:
    """One process owns the site, including its requests and background jobs."""

    def __init__(self, path, doc, factory, closed, is_active):
        self.is_active = is_active
        self.path = path
        self.doc = doc
        self.closed = closed
        self._condition = threading.Condition()
        self._requests = 0
        self._draining = False
        self.done = threading.Event()
        self._lock = writer_lock(path.parent, doc['environment'])
        self._lock.__enter__()
        try:
            self.root, self.identity = validate_writer(path.parent, doc)
            if not self.valid():
                raise ValueError('Writer approval revoked')
            self.site, self.stop = factory(self.root)
            threading.Thread(target=self._watch, name='phase1-writer', daemon=True).start()
        except BaseException:
            self._lock.__exit__(None, None, None)
            raise

    def valid(self):
        try:
            return (self.is_active() and read_binding(self.path, self.doc['environment']) == self.doc
                    and file_identity(self.root, self.doc) == self.identity)
        except (OSError, KeyError, ValueError, TypeError):
            return False

    def _watch(self):
        # Revocation must also stop background workers when HTTP is idle.
        while self.valid():
            time.sleep(0.2)
        with self._condition:
            self._draining = True
            self._condition.wait_for(lambda: self._requests == 0)
        self.stop()
        self._lock.__exit__(None, None, None)
        self.done.set()

    def __call__(self, *args):
        with self._condition:
            accepted = not self._draining and self.valid()
            if accepted:
                self._requests += 1
        if not accepted:
            return self.closed(*args)
        try:
            return self.site(*args)
        finally:
            with self._condition:
                self._requests -= 1
                self._condition.notify_all()
