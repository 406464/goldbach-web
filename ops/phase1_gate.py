"""Phase-one release. No legacy service startup, HTTP unlock or business writer."""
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
import subprocess
import sys
import tempfile
import uuid

OPS = Path(__file__).resolve().parent
WEB = OPS.parent / 'deploy'
CATALOGUE = ('revision', 'gaps.json', 'problems.json', 'history.json')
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
    if os.path.lexists(folder/'approved.json'):
        raise ValueError('Already open. Pause before replacing the batch.')
    batch = uuid.uuid4().hex
    root = safe_output(folder / batch, (args.backup_root, args.merged_dir, args.catalogue))
    root.mkdir(mode=0o700)
    before = snapshot(args.merged_dir)
    catalog_hashes = {n:digest(args.catalogue/n) for n in CATALOGUE}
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
    for name in CATALOGUE:
        src = args.catalogue / name
        if not src.is_file() or src.is_symlink():
            raise ValueError('Missing catalogue file: ' + name)
        shutil.copyfile(src, root/'catalogue'/name)
        if digest(root/'catalogue'/name) != catalog_hashes[name]:
            raise ValueError('Catalogue changed during verification')
    if args.environment != 'local':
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
                   hashes={name:digest(root/name) for name in FILES})
    with (root/'approval.json').open('x') as f:
        json.dump(receipt, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    # One atomic decision, only after all checks. Keep the original evidence.
    temp = root/'approval.tmp'
    shutil.copyfile(root/'approval.json', temp)
    os.replace(temp, folder/'approved.json')
    print('已放行三库只读浏览，写入仍关闭。验收记录', root)


def main():
    os.umask(0o077)
    sys.path.insert(0, str(WEB))
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('status','hold','open-readonly'))
    p.add_argument('--state-dir', type=Path, required=True)
    p.add_argument('--environment', choices=('local','staging','production'), required=True)
    p.add_argument('--site-sha', required=True)
    p.add_argument('--backup-root', type=Path)
    p.add_argument('--merged-dir', type=Path)
    p.add_argument('--catalogue', type=Path)
    p.add_argument('--confirm-writers-stopped', action='store_true')
    args = p.parse_args()
    state = args.state_dir.resolve(strict=True)
    folder = control(state, args.environment, args.site_sha)
    if folder.is_symlink():
        p.error('Refusing control directory symlink')
    if args.action == 'status':
        print('存在只读放行记录，请核对 /health' if (folder/'approved.json').is_file() else '维护中')
        return
    if args.action == 'open-readonly':
        if not all((args.backup_root, args.merged_dir, args.catalogue, args.confirm_writers_stopped)):
            p.error('Provide --backup-root, --merged-dir, --catalogue and --confirm-writers-stopped')
        for source in (args.backup_root,args.merged_dir,args.catalogue):
            if state.is_relative_to(source.resolve(strict=True)):
                p.error('State directory must be separate from protected input')
    folder.mkdir(mode=0o700, exist_ok=True)
    with (folder/'operator.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == 'hold':
            (folder/'approved.json').unlink(missing_ok=True)
            print('维护中，放行记录已撤销。保留数据库及验收档案。')
        else:
            authorize(args, folder)


class Gate:
    def __init__(self, state, env, sha, origin, creds, active_slot):
        self.folder = control(state, env, sha)
        self.env, self.sha, self.creds, self.origin = env, sha, creds, origin
        self.slot = active_slot
        self.template = (WEB/'web/maintenance.html').read_text(encoding='utf-8')
        self.closed = self.wrap(BaseHTTPRequestHandler, None)

    def current(self):
        # Called at each request boundary by both the Unix and TCP runners.
        marker = self.folder / 'approved.json'
        try:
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
