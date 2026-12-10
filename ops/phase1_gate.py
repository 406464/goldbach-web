"""Offline approval and runtime routing for maintenance, read-only and read-write service."""
import argparse
import base64
import fcntl
from functools import lru_cache
import hashlib
import hmac
from html import escape
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sqlite3
import subprocess
import sys
import uuid

if __package__:
    from . import phase1_writer as writer
else:
    import phase1_writer as writer

OPS = Path(__file__).resolve().parent
WEB = OPS.parent / 'deploy'
CATALOGUE = ('revision', 'gaps.json', 'problems.json', 'history.json')
OPTIONAL = ('openings.json', 'verified-imports.json', 'proof-base-revision', 'dependency-overlay.json', 'ROADMAP.md')
DATABASES = ('goldbach.sqlite3', 'activity.sqlite3', 'fact-graph.sqlite', 'workspace.json')
FILES = tuple('work/' + x for x in DATABASES) + tuple('catalogue/' + x for x in CATALOGUE)


def digest(path):
    with path.open('rb') as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
        return h.hexdigest()


def control(state, env, sha):
    if env not in ('production', 'staging', 'local') or not re.fullmatch('[a-f0-9]{40}', sha):
        raise ValueError('Require environment and full deployed Git SHA')
    return state / ('phase1-' + env + '-' + sha)


def regular(path):
    item = path.lstat()
    if not stat.S_ISREG(item.st_mode) or item.st_nlink != 1:
        raise ValueError('Expected a private regular file')
    return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns


def fingerprint(root):
    for folder in (root, root/'work', root/'catalogue'):
        if not stat.S_ISDIR(folder.lstat().st_mode):
            raise ValueError('Unexpected directory link')
    for name in DATABASES[:2]:
        for suffix in ('-wal', '-journal'):
            path = root/'work'/(name + suffix)
            try:
                if regular(path)[2]:
                    raise ValueError('Unexpected writes on read-only batch')
            except FileNotFoundError:
                pass
    return tuple(regular(root / name) for name in FILES)


def load_app(root, origin):
    from serve_sqlite_3db import build
    app = build(root/'work', root/'catalogue', origin)
    revision = (root/'catalogue/revision').read_text(encoding='ascii').strip()
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Invalid catalogue revision')
    app.RELEASE_SHA = revision
    return app


def authorize(args, folder):
    """Re-run the independent checks before creating a new, immutable approval."""
    from prepare_sqlite_3db import prepare, snapshot
    from sqlite_3db.files import safe_output
    if args.action == 'open-readonly' and os.path.lexists(folder/'approved.json'):
        raise ValueError('Already open. Pause before replacing the batch.')
    marker = folder / 'approved.json'
    if os.path.lexists(marker):
        regular(marker)
    batch = uuid.uuid4().hex
    root = safe_output(folder / batch, (args.backup_root, args.merged_dir, args.catalogue))
    root.mkdir(mode=0o700)
    before = snapshot(args.merged_dir)
    names = list(CATALOGUE)
    if args.action == 'open':
        names.extend(n for n in OPTIONAL if os.path.lexists(args.catalogue/n))
        key_hash = writer.key_digest(folder.parent)
    catalog_hashes = {n:digest(args.catalogue/n) for n in names}
    for name in ('verify_sqlite_3db', 'audit_sqlite_3db_history', 'compare_sqlite_3db_results'):
        cmd = [sys.executable, '-B', str(OPS/(name+'.py')), '--backup-root', str(args.backup_root),
               '--merged-dir', str(args.merged_dir), '--report', str(root/(name+'.json'))]
        if name == 'compare_sqlite_3db_results':
            cmd.append('--with-runtime')
        if name == 'audit_sqlite_3db_history':
            cmd += ['--review', str(root/'review.json')]
        subprocess.run(cmd, check=True)
    prepared = prepare(args.merged_dir, root/'work')
    if snapshot(args.merged_dir) != before or prepared['source_sha256'] != before:
        raise ValueError('Frozen migration batch changed')
    (root/'catalogue').mkdir(mode=0o700)
    for name in names:
        src = args.catalogue / name
        if not src.is_file() or src.is_symlink():
            raise ValueError('Missing catalogue file: ' + name)
        shutil.copyfile(src, root/'catalogue'/name)
        if digest(root/'catalogue'/name) != catalog_hashes[name]:
            raise ValueError('Catalogue changed during verification')
    if args.environment != 'local' or args.action == 'open':
        graph = args.catalogue/'fact-graph.sqlite'
        if digest(graph) != before['fact-graph.sqlite']:
            raise ValueError('Catalogue graph does not match the frozen graph')
    before_read = fingerprint(root)
    app = load_app(root, 'http://127.0.0.1')
    for desk in app.DESKS.values():
        app.board_snapshot(desk)
    if before_read != fingerprint(root) or any(
            digest(args.catalogue/name) != value for name, value in catalog_hashes.items()):
        raise ValueError('Read probe changed working set')
    receipt = dict(version=1, environment=args.environment, site_revision=args.site_sha, batch=batch,
                   operation_id=args.operation_id,
                   hashes={name:digest(root/name) for name in FILES})
    if args.action == 'open':
        receipt.update(version=2, owner=args.site_sha, enabled=True, key_hash=key_hash)
        receipt['hashes'].update({'catalogue/' + name: value for name, value in catalog_hashes.items()})
        receipt.update(data_ids=writer.data_ids(root), held_hashes=writer.pair_hashes(root, checkpoint=True))
        writer.atomic_json(root / 'approval.json', receipt)
        writer.validate_writer(folder.parent, receipt)
        # A missing binding must never silently re-seed an already written pair.
        marker.unlink(missing_ok=True)
        binding = writer.writer_path(folder.parent, args.environment)
        writer.atomic_json(writer.pin_path(folder.parent, args.environment), writer.pin(receipt))
        writer.atomic_json(binding, dict(receipt, enabled=False))
        writer.enable(binding, receipt)
    else:
        writer.atomic_json(root / 'approval.json', receipt)
        writer.atomic_json(folder / 'approved.json', receipt)
        print('已放行三库只读浏览，写入仍关闭。验收记录', root)


def operate(args, state, folder):
    binding = writer.writer_path(state, args.environment)
    bound = os.path.lexists(binding)
    if not bound and os.path.lexists(writer.pin_path(state, args.environment)):
        raise ValueError('可写工作集绑定已丢失，禁止重新导入，请核对原批次并恢复绑定')
    marker = folder / 'approved.json'
    if args.action == 'status':
        if bound:
            doc = writer.read_binding(binding, args.environment)
            if doc['enabled'] and doc['site_revision'] == args.site_sha:
                print('已批准三库读写，请核对 /health')
                return
        elif marker.is_file():
            print('存在只读放行记录，请核对 /health')
            return
        print('维护中')
        return
    if args.action == 'hold':
        if bound:
            doc = writer.read_binding(binding, args.environment)
            # Revocation is environment-wide, including a retired release after a slot change.
            if args.if_operation and doc.get('operation_id') != args.if_operation:
                raise ValueError('放行操作号不匹配，未撤销其它操作')
            if doc['enabled']:
                doc = dict(doc, enabled=False, sealing=True)
                writer.atomic_json(binding, doc)
        if marker.exists() and not bound and args.if_operation:
            if json.loads(marker.read_bytes()).get('operation_id') != args.if_operation:
                raise ValueError('只读放行操作号不匹配')
        if not bound:
            marker.unlink(missing_ok=True)
        with writer.writer_lock(state, args.environment, wait=90):
            if bound:
                writer.finish_hold(state, doc)
            print('维护中，站点写进程已退出。保留原工作库及验收档案。')
        return
    if not args.confirm_writers_stopped:
        raise ValueError('请确认旧槽和独立写入任务均已停止，并传入 --confirm-writers-stopped')
    with writer.writer_lock(state, args.environment):
        if bound:
            if args.action != 'open' or any((args.backup_root, args.merged_dir, args.catalogue)):
                raise ValueError('已有可写工作集，禁止重新导入或退回旧只读快照。用 open 恢复现有数据')
            doc = writer.read_binding(binding, args.environment)
            if doc['enabled']:
                raise ValueError('请先对原写端执行 hold')
            writer.validate_writer(state, doc)
            writer.enable(binding, dict(doc, enabled=True, site_revision=args.site_sha,
                                        operation_id=args.operation_id))
            return
        if not args.backup_root or not args.merged_dir:
            raise ValueError('首次放行需要 --backup-root 和 --merged-dir')
        args.catalogue = args.catalogue or args.backup_root / 'content/current'
        authorize(args, folder)


def main():
    os.umask(0o077)
    sys.path.insert(0, str(WEB))
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('status','hold','open-readonly','open'))
    p.add_argument('--state-dir', type=Path, required=True)
    p.add_argument('--environment', choices=('local','staging','production'), required=True)
    p.add_argument('--site-sha', required=True)
    p.add_argument('--backup-root', type=Path)
    p.add_argument('--merged-dir', type=Path)
    p.add_argument('--catalogue', type=Path)
    p.add_argument('--confirm-writers-stopped', action='store_true')
    p.add_argument('--operation-id', default=uuid.uuid4().hex)
    p.add_argument('--if-operation', help='仅撤销指定操作号的授权')
    args = p.parse_args()
    if (not re.fullmatch('[a-f0-9]{32}', args.operation_id)
            or (args.if_operation is not None and (args.action != 'hold' or not re.fullmatch('[a-f0-9]{32}', args.if_operation)))):
        p.error('无效的操作号')
    state = args.state_dir.resolve(strict=True)
    folder = control(state, args.environment, args.site_sha)
    if folder.is_symlink():
        p.error('Refusing control directory symlink')
    try:
        if args.action == 'status':
            operate(args, state, folder)
            return
        for source in (args.backup_root, args.merged_dir, args.catalogue):
            if source is not None:
                source = source.resolve(strict=True)
                if state.is_relative_to(source) or source.is_relative_to(state):
                    raise ValueError('State directory must be separate from protected input')
        folder.mkdir(mode=0o700, exist_ok=True)
        with (state / f'phase1-{args.environment}-operator.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            operate(args, state, folder)
    except (OSError, ValueError, KeyError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        p.error(str(exc))


class Gate:
    def __init__(self, state, env, sha, origin, creds, active_slot, *, writer_factory=None):
        self.folder = control(state, env, sha)
        self.env, self.sha, self.creds, self.origin = env, sha, creds, origin
        self.binding = writer.writer_path(state, env)
        self.writer_factory = writer_factory
        # The Compose socket runner supplies this after binding its private candidate.
        self.is_active = lambda: os.getenv('STATE_DIRECTORY') != '/state'
        self.writer = None
        self.slot = active_slot
        self.template = (WEB/'web/maintenance.html').read_text(encoding='utf-8')
        self.closed = self.wrap(BaseHTTPRequestHandler, None)

    def current(self):
        # Called at each request boundary by both the Unix and TCP runners.
        marker = self.folder / 'approved.json'
        try:
            if os.path.lexists(self.binding):
                doc = writer.read_binding(self.binding, self.env)
                if not doc['enabled'] or doc['site_revision'] != self.sha or self.writer_factory is None or not self.is_active():
                    return self.closed
                if self.writer is None or self.writer.done.is_set():
                    self.writer = writer.Writer(self.binding, doc, self.writer_factory, self.closed, self.is_active)
                return self.writer if self.writer.doc == doc and self.writer.valid() else self.closed
            if os.path.lexists(writer.pin_path(self.folder.parent, self.env)):
                return self.closed
            if self.folder.is_symlink() or regular(marker)[2] > 8192:
                return self.closed
            raw = marker.read_bytes()
            data = json.loads(raw)
            if (data['version'] != 1 or data['environment'] != self.env or data['site_revision'] != self.sha
                    or not re.fullmatch('[a-f0-9]{32}', data['batch'])):
                return self.closed
            root = self.folder / data['batch']
            return self.opened(raw, root, fingerprint(root))
        except FileNotFoundError:
            return self.closed
        except Exception as exc:
            print('Phase 1 approval rejected:', type(exc).__name__, file=sys.stderr)
            return self.closed

    @lru_cache(maxsize=1)
    def opened(self, raw, root, signature):
        from serve_sqlite_3db import make_handler
        if json.loads(raw)['hashes'] != {name:digest(root/name) for name in FILES}:
            raise ValueError('Read-only batch mismatch')
        app = load_app(root, self.origin)
        if signature != fingerprint(root):
            raise ValueError('Working set changed during load')
        return self.wrap(make_handler(app, published=self.env != 'local'), app)

    def wrap(self, base, app):
        from web import static_release
        gate = self

        class Handler(base):
            def log_message(self, *args):
                # Never log OAuth URLs, webhook bodies or authorization headers.
                pass

            def respond(self, status, body, mime='application/json'):
                if isinstance(body, dict):
                    body = json.dumps(body).encode()
                self.close_connection = True
                self.send_response(status)
                self.send_header('Content-Type', mime + '; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store, max-age=0')
                self.send_header('Connection', 'close')
                self.send_header('X-Robots-Tag', 'noindex, nofollow')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'self' 'unsafe-inline' https://static.goldbach.tech; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
                if status == 401:
                    self.send_header('WWW-Authenticate', 'Basic realm="Goldbach staging"')
                if status == 503 or (app is None and mime == 'text/html'):
                    self.send_header('Retry-After', '120')
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(body)

            def parse_request(self):
                if not super().parse_request():
                    return False
                if gate.env == 'staging':
                    try:
                        key = (gate.creds/'staging-basic').read_bytes().strip()
                    except OSError:
                        key = b''
                    expected = b'Basic ' + base64.b64encode(key)
                    if not key or not any(hmac.compare_digest(self.headers.get(k,'').encode(), expected)
                                          for k in ('Authorization','X-Goldbach-Staging-Auth')):
                        self.respond(401, {'error':'unauthorized'})
                        return False
                # Intercept before method dispatch, including unknown methods and callbacks.
                read = self.command in ('GET','HEAD')
                path = self.path.partition('?')[0]
                if read and path == '/health':
                    code, frontend = static_release.health(gate.sha)
                    self.respond(code, dict(frontend, environment=gate.env, site_revision=gate.sha,
                        active_slot=gate.slot(), maintenance=app is None, writes_enabled=False,
                        writer_slot_active=gate.is_active(),
                        mode='maintenance' if app is None else 'three-db-readonly',
                        catalogue_revision=app.RELEASE_SHA if app else None, proof_base_revision=None))
                elif not read or (app is None and ('/api/' in path or path.startswith(('/internal/', '/downloads/')))):
                    self.respond(503, {'error':'maintenance' if app is None else 'read_only', 'retry_after':120})
                elif app is not None:
                    return True
                elif path == '/site.css':
                    self.respond(200, b'/* Maintenance styles are embedded. */', 'text/css')
                else:
                    _, frontend = static_release.health(gate.sha)
                    css = escape(frontend.get('static_stylesheet_url') or 'site.css', quote=True)
                    # Existing host-side slot probes require HTML 200 + the pinned CSS at /.
                    self.respond(200 if path == '/' else 503,
                                 gate.template.replace('__STYLESHEET__', css).encode(), 'text/html')
                return False

        return Handler


if __name__ == '__main__':
    main()
