"""Run inside a network-isolated staging maintenance container as the Web UID."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
import uuid


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checkpoint(rec, wr, state, root, doc, out):
    # The caller already holds both standard maintenance locks. Reuse the
    # release's verified copy and restore format without reacquiring either lock.
    inputs = (root, state / 'control-plane/proofs', state / 'control-plane/submissions')
    size = sum(p.stat().st_size for base in inputs for p in base.rglob('*') if p.is_file())
    index = state / 'control-plane/verified-imports.json'
    size += index.stat().st_size if index.is_file() else 0
    require(shutil.disk_usage(out.parent).free > size + 1024 ** 3, 'insufficient space for a staging checkpoint')
    with rec.publish_directory(out, (state,)) as stage:
        data = stage / 'state'
        dest = data / root.relative_to(state)
        rec.clone(root, dest, doc)
        rec.copy_assets(state, data)
        rec.copy_verified(root / 'approval.json', dest / 'approval.json', wr.digest(root / 'approval.json'))
        wr.atomic_json(wr.pin_path(data, 'staging'), wr.pin(doc))
        wr.atomic_json(wr.writer_path(data, 'staging'), doc)
        wr.verify_hold(root, doc)
        manifest = dict(format=1, environment='staging', batch=doc['batch'], checkpoint=uuid.uuid4().hex,
                        files=rec.inventory(data), watermarks=rec.watermarks(dest / 'work'))
        wr.atomic_json(stage / 'manifest.json', manifest)
        sha = wr.digest(stage / 'manifest.json')
    info = rec.verify_backup(out, 'staging', sha)
    require(info['checkpoint'] == manifest['checkpoint'], 'checkpoint did not verify')
    print('CHECKPOINT ' + json.dumps(dict(manifest_sha256=sha, checkpoint=info['checkpoint'],
                                          files=len(info['files']))), flush=True)


def handoff(old, new, owner, batch, prior_operation, operation, slot):
    # Called by a host-owned tool, never from an HTTP handler.
    import re
    require(all(re.fullmatch('[0-9a-f]{40}', x) for x in (old, new, owner)) and old != new, 'invalid revision')
    require(all(re.fullmatch('[0-9a-f]{32}', x) for x in (batch, prior_operation, operation)), 'invalid receipt')
    require(os.environ.get('WEB_ENV') == 'staging' and os.environ.get('SITE_SHA') == new
            and os.getuid() != 0 and slot in ('blue', 'green'), 'not a staging maintenance container')
    sys.path[:0] = ['/app/ops', '/app/deploy', '/app']
    import phase1_gate as gate
    import phase1_recovery as rec
    import phase1_writer as wr

    state = Path('/state')
    binding = wr.writer_path(state, 'staging')
    folder = gate.control(state, 'staging', new)
    require(not folder.is_symlink(), 'invalid gate directory')
    def routed():
        require(os.readlink('/routing/active.sock') == slot + '/site.sock'
                and os.path.samefile('/routing/active.sock', '/socket/site.sock'), 'active slot changed')

    args = SimpleNamespace(action='hold', environment='staging', site_sha=new, if_operation=prior_operation,
                           confirm_writers_stopped=True, operation_id=operation,
                           backup_root=None, merged_dir=None, catalogue=None)
    # A simultaneous manual hold either wins before this comparison or runs
    # after automatic open and revokes it. There is no unlocked hold/open gap.
    with (state / 'phase1-staging-operator.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        routed()
        doc = wr.read_binding(binding, 'staging')
        if not doc['enabled'] or doc.get('operation_id') != prior_operation:
            print('SKIPPED operator changed the grant', flush=True)
            return
        require((doc['owner'], doc['batch'], doc['site_revision']) == (owner, batch, old),
                'previous staging grant changed')
        folder.mkdir(mode=0o700, exist_ok=True)
        gate.operate(args, state, folder)
        with wr.writer_lock(state, 'staging'):
            held = wr.read_binding(binding, 'staging')
            require(not held['enabled'] and held['operation_id'] == prior_operation, 'writer did not drain')
            root, _ = wr.validate_writer(state, held)
            checkpoint(rec, wr, state, root, held, Path('/backup/checkpoint'))
        routed()
        args.action, args.if_operation = 'open', None
        gate.operate(args, state, folder)
        now = wr.read_binding(binding, 'staging')
        require(now['enabled'] and now['operation_id'] == operation and now['site_revision'] == new
                and now['data_ids'] == held['data_ids'] and now['batch'] == batch, 'grant mismatch')
        print('OPENED', flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    handoff(*sys.argv[1:])
