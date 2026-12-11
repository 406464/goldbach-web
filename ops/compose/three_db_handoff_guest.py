"""Run inside a network-isolated maintenance container as the Web UID."""
from contextlib import closing
import fcntl
import json
import re
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from types import SimpleNamespace


def require(condition, message):
    if not condition:
        raise ValueError(message)


def schema(work):
    result = {}
    for name in ('goldbach.sqlite3', 'activity.sqlite3', 'fact-graph.sqlite'):
        with closing(sqlite3.connect((work / name).as_uri() + '?mode=ro', uri=True)) as db:
            result[name] = (db.execute('PRAGMA user_version').fetchone(), db.execute('PRAGMA application_id').fetchone(),
                            db.execute('SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name').fetchall())
    return result


def checkpoint(rec, state, env, root, doc, out):
    # Reserve space for one full point. Never delete an older point to make room.
    inputs = (root, state / 'control-plane/proofs', state / 'control-plane/submissions')
    sizes = [sum(p.stat().st_size for p in base.rglob('*') if p.is_file()) for base in inputs]
    size = sum(sizes) + sizes[0]  # checkpoint plus temporary candidate preflight copy
    index = state / 'control-plane/verified-imports.json'
    size += index.stat().st_size if index.is_file() else 0
    require(shutil.disk_usage(out.parent).free > size + 1024 ** 3, 'insufficient checkpoint space')
    point = rec.backup_held(state, env, out, root, doc)
    verified = rec.verify_backup(out, env, point['manifest_sha256'])
    require(verified['checkpoint'] == point['checkpoint'], 'checkpoint mismatch')
    print('CHECKPOINT ' + json.dumps(point), flush=True)
    # Never let candidate startup touch live data or the verified checkpoint.
    with tempfile.TemporaryDirectory(dir=out.parent, prefix='.probe-') as folder:
        probe = Path(folder)
        rec.clone(root, probe, doc)
        before = schema(probe / 'work')
        rec.preflight(probe)
        require(schema(probe / 'work') == before, 'candidate changed the database schema; declare a migration')
    rec.writer.verify_hold(root, doc)


def handoff(env, old, new, owner, batch, prior_operation, operation, slot):
    # Called by a host-owned tool, never from an HTTP handler.
    require(all(re.fullmatch('[0-9a-f]{40}', x) for x in (old, new, owner)) and old != new, 'invalid revision')
    require(all(re.fullmatch('[0-9a-f]{32}', x) for x in (batch, prior_operation, operation)), 'invalid receipt')
    require(env in ('staging', 'production') and os.environ.get('WEB_ENV') == env and os.environ.get('SITE_SHA') == new
            and os.getuid() != 0 and slot in ('blue', 'green'), 'unexpected maintenance container')
    sys.path[:0] = ['/app/ops', '/app/deploy', '/app']
    def routed():
        require(os.readlink('/routing/active.sock') == slot + '/site.sock'
                and os.path.samefile('/routing/active.sock', '/socket/site.sock'), 'active slot changed')
    transfer(Path('/state'), Path('/backup/checkpoint'), env, old, new, owner, batch, prior_operation, operation, routed)


def transfer(state, out, env, old, new, owner, batch, prior_operation, operation, routed):
    if __package__:
        from .. import phase1_gate as gate, phase1_recovery as rec, phase1_writer as wr
    else:
        import phase1_gate as gate
        import phase1_recovery as rec
        import phase1_writer as wr

    binding = wr.writer_path(state, env)
    folder = gate.control(state, env, new)
    require(not folder.is_symlink(), 'invalid gate directory')
    args = SimpleNamespace(action='hold', environment=env, site_sha=new, if_operation=prior_operation,
                           confirm_writers_stopped=True, operation_id=operation,
                           backup_root=None, merged_dir=None, catalogue=None)
    # A simultaneous manual hold either wins before this comparison or runs
    # after automatic open and revokes it. There is no unlocked hold/open gap.
    with (state / f'phase1-{env}-operator.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        routed()
        doc = wr.read_binding(binding, env)
        if not doc['enabled'] or doc.get('operation_id') != prior_operation:
            print('SKIPPED operator changed the grant', flush=True)
            return
        require((doc['owner'], doc['batch'], doc['site_revision']) == (owner, batch, old),
                'previous grant changed')
        folder.mkdir(mode=0o700, exist_ok=True)
        gate.operate(args, state, folder)
        with wr.writer_lock(state, env):
            held = wr.read_binding(binding, env)
            require(not held['enabled'] and held['operation_id'] == prior_operation, 'writer did not drain')
            root = wr.working_root(state, held)
            checkpoint(rec, state, env, root, held, out)
        routed()
        args.action, args.if_operation = 'open', None
        gate.operate(args, state, folder)
        now = wr.read_binding(binding, env)
        require(now['enabled'] and now['operation_id'] == operation and now['site_revision'] == new
                and now['data_ids'] == held['data_ids'] and now['batch'] == batch, 'grant mismatch')
        print('OPENED', flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    handoff(*sys.argv[1:])
