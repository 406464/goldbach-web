"""Exercise the real production receipt format and a local release against disposable three-DB files."""
from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from ops import phase1_recovery, phase1_writer
from ops.compose import production_handoff as prod, three_db_handoff as hostlib, three_db_handoff_guest as guest

if __package__:
    from .test_phase1_release import ApprovalFixture, SHA as OLD
else:
    from test_phase1_release import ApprovalFixture, SHA as OLD


NEW, OWNER = '2' * 40, '3' * 40
BATCH, PRIOR, INV = '4' * 32, '5' * 32, '6' * 32


def host(root, state):
    compose = root / 'compose'
    (compose / 'receipt').mkdir(parents=True)
    (compose / 'release.lock').touch()
    (root / 'run').mkdir()
    h = prod.Host(compose=compose, site=state, policy=root / 'policy.json', runtime=root / 'run',
                  credentials=root / 'credentials', checkpoints=root / 'checkpoints')
    manifest = compose / 'releases' / NEW / 'ops/compose/three-db-release.json'
    manifest.parent.mkdir(parents=True)
    hostlib.save(manifest, dict(action='reuse', data_epoch=1))
    return h, manifest


def route(h, slot, sha, **overrides):
    active = h.compose / 'active.sock'
    active.unlink(missing_ok=True)
    active.symlink_to(slot + '/site.sock')
    (h.compose / 'releases/MAIN_SHA').write_text(sha + '\n')
    status = dict(branch='main', repo='Goldbach-Proofs/goldbach-web', active_slot=slot, active_sha=sha,
                  ci_check_id=100 if sha == OLD else 101, previous_sha=OLD, hold_sha=None, failed_sha=None, error=None)
    hostlib.save(h.compose / 'receipt/prod-release-status.json', dict(status, **overrides))


class ProductionReceipts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.h, self.manifest = host(root, root / 'state')
        self.h.state.mkdir()
        self.pin = dict(environment='production', owner=OWNER, batch=BATCH)
        hostlib.save(self.h.policy, dict(self.pin, data_epoch=1))
        hostlib.save(self.h.state / 'phase1-production-origin.json', self.pin)
        self.grant()
        route(self.h, 'blue', OLD)
        self.health = self.mock('health')
        self.transfer = self.mock('transfer', side_effect=AssertionError('unexpected grant'))
        self.retain = self.mock('retain_maintenance')

    def mock(self, name, **options):
        mock = patch.object(prod.Host, name, **options)
        self.addCleanup(mock.stop)
        return mock.start()

    def grant(self, **values):
        writer = dict(self.pin, enabled=True, sealing=False, version=2, site_revision=OLD, operation_id=PRIOR)
        hostlib.save(self.h.binding_path, dict(writer, **values))

    def call(self, action):
        return prod.execute(action, self.h, INV)

    def test_untrusted_main_or_ci_receipt_rejected(self):
        for change in (dict(repo='fork/web'), dict(branch='dev'), dict(active_slot='green'),
                       dict(ci_check_id=None), dict(ci_check_id=True), dict(ci_check_id=-1)):
            with self.subTest(change=change):
                route(self.h, 'blue', OLD, **change)
                with self.assertRaises(ValueError):
                    self.call('capture')
        route(self.h, 'blue', OLD)
        (self.h.compose / 'releases/MAIN_SHA').write_text(NEW)
        with self.assertRaises(ValueError):
            self.call('capture')
        self.assertFalse((self.h.runtime / 'before.json').exists())

    def test_receipt_must_advance_and_name_the_deployed_predecessor(self):
        for change in (dict(ci_check_id=100), dict(previous_sha=OWNER)):
            route(self.h, 'blue', OLD)
            self.call('capture')
            route(self.h, 'green', NEW, **change)
            with self.assertRaises(ValueError):
                self.call('apply')
        self.transfer.assert_not_called()

    def test_no_poll_rollback_or_implicit_first_open(self):
        self.call('capture')
        self.call('apply')
        for change in (dict(hold_sha=NEW), dict(failed_sha=NEW), dict(error='fetch failed')):
            route(self.h, 'blue', OLD)
            self.call('capture')
            route(self.h, 'green', NEW, **change)
            self.call('apply')
        self.h.binding_path.unlink()
        route(self.h, 'blue', OLD)
        self.call('capture')
        route(self.h, 'green', NEW)
        self.call('apply')
        self.transfer.assert_not_called()
        self.assertFalse(self.h.binding_path.exists())

    def test_hand_hold_or_newer_operator_grant_after_capture_is_preserved(self):
        for change in (dict(enabled=False), dict(operation_id='a' * 32), dict(sealing=True), dict(batch='b' * 32)):
            route(self.h, 'blue', OLD)
            self.grant()
            self.call('capture')
            route(self.h, 'green', NEW)
            self.grant(**change)
            self.call('apply')
        self.transfer.assert_not_called()
        self.retain.assert_not_called()

    def test_absent_policy_preserves_manual_and_wrong_environment_or_missing_epoch_is_rejected(self):
        self.h.policy.unlink()
        self.call('capture')
        for policy in (self.pin, dict(self.pin, environment='staging', data_epoch=1)):
            hostlib.save(self.h.policy, policy)
            with self.assertRaises(ValueError):
                self.call('capture')
        self.transfer.assert_not_called()
        self.assertFalse((self.h.runtime / 'before.json').exists())

    def test_missing_invalid_migration_or_new_epoch_seals_only_previous_operation(self):
        for value in (None, b'{}', b'[]', b'{"action":"reuse","data_epoch":true}', b'{"action":"reuse","data_epoch":2}',
                      b'{"action":"migration","data_epoch":1}'):
            with self.subTest(value=value):
                route(self.h, 'blue', OLD)
                self.call('capture')
                route(self.h, 'green', NEW)
                if value is None:
                    self.manifest.unlink()
                else:
                    self.manifest.write_bytes(value)
                if value in (b'{"action":"reuse","data_epoch":2}', b'{"action":"migration","data_epoch":1}'):
                    self.call('apply')
                else:
                    with self.assertRaises((ValueError, FileNotFoundError)):
                        self.call('apply')
                self.assertEqual(self.retain.call_args.args[0]['prior_operation'], PRIOR)
                self.retain.assert_called_once()
                self.retain.reset_mock()
        self.transfer.assert_not_called()

    def test_container_identity_and_receipt_mount(self):
        h = self.h
        name = 'goldbach-prod-blue-web-1'
        mounts = [('/app', h.compose / 'releases' / OLD, False), ('/state', h.state, True),
                  ('/routing', h.compose, False), ('/receipt', h.compose / 'receipt', False),
                  ('/socket', h.compose / 'blue', True), ('/credentials', h.credentials, False)]
        doc = dict(Name='/' + name, Id='a' * 64, Config=dict(User='62166:62166', Env=['WEB_ENV=production', 'SITE_SHA=' + OLD]),
                   State=dict(Running=True), Mounts=[dict(Destination=d, Source=str(s), RW=w) for d, s, w in mounts])
        with patch.object(hostlib, 'run', side_effect=lambda *a: json.dumps([doc]).encode()):
            self.assertEqual(h.container('blue', OLD, running=True)['Name'], '/' + name)
            for alter, undo in ((lambda: doc['Config'].update(User='0:0'), lambda: doc['Config'].update(User='62166:62166')),
                                (lambda: doc['Mounts'][3].update(RW=True), lambda: doc['Mounts'][3].update(RW=False)),
                                (lambda: doc['State'].update(Running=False), lambda: doc['State'].update(Running=True))):
                alter()
                with self.assertRaises(ValueError):
                    h.container('blue', OLD, running=True)
                undo()

    def test_pin_is_explicit_private_and_never_changes_or_overwrites_the_grant(self):
        self.h.policy.unlink()
        original = self.h.binding_path.read_bytes()
        with self.assertRaises(ValueError):
            hostlib.pin_policy(self.h, OWNER, 'f' * 32, 1)
        self.assertFalse(self.h.policy.exists())
        with patch.object(prod.Host, 'container'):
            hostlib.pin_policy(self.h, OWNER, BATCH, 1)
            with self.assertRaises(FileExistsError):
                hostlib.pin_policy(self.h, OWNER, BATCH, 2)
        self.assertEqual(hostlib.load(self.h.policy, private=True), dict(self.pin, data_epoch=1))
        self.assertEqual(self.h.binding_path.read_bytes(), original)
        self.h.policy.chmod(0o644)
        with self.assertRaises(ValueError):
            self.call('capture')

    def test_drain_distinguishes_writers_from_readers_and_tmpfs(self):
        current = 'a' * 64
        active = dict(Id=current, Mounts=[dict(Type='bind', Source=str(self.h.state), RW=True)])
        other = dict(Id='b' * 64, Mounts=[dict(Type='tmpfs', Source='', RW=True),
                                         dict(Type='bind', Source=str(self.h.state), RW=False)])
        fd = self.h.runtime / '42/fd/9'
        fd.parent.mkdir(parents=True)
        fd.symlink_to(self.h.state / 'database.sqlite3')
        info = self.h.runtime / '42/fdinfo/9'
        info.parent.mkdir(parents=True)
        with patch.object(Path, 'glob', return_value=[fd]), \
             patch.object(hostlib, 'run', side_effect=lambda *a: b'cid' if a[1] == 'ps' else json.dumps([active, other]).encode()):
            info.write_text('flags:    0100000\n')
            self.h.assert_drained(current)
            info.write_text('flags:    0100002\n')
            with self.assertRaisesRegex(ValueError, 'open for writing'):
                self.h.assert_drained(current)
            other['Mounts'][1]['RW'] = True
            with self.assertRaisesRegex(ValueError, 'another writable state'):
                self.h.assert_drained(current)

    def test_failure_after_checkpoint_keeps_independent_receipt(self):
        receipt = dict(checkpoint='a' * 32, manifest_sha256='b' * 64, files=30)
        (self.h.runtime / 'handoff.log').write_text('CHECKPOINT ' + json.dumps(receipt) + '\ncandidate failed\n')
        with self.assertRaises(RuntimeError):
            self.h.finish_transfer(self.h.runtime, 1)
        self.assertEqual(hostlib.load(self.h.runtime / 'receipt.json'), receipt)

    def test_cleanup_failure_keeps_pending_and_still_checks_revocation(self):
        pending = self.h.compose / 'production-handoff-pending.json'
        hostlib.save(pending, dict(route=self.h.route(), operation=PRIOR))
        self.mock('stop_helper', side_effect=RuntimeError('Docker unavailable'))
        revoke = self.mock('revoke_if_ours')
        with self.assertRaises(RuntimeError):
            self.call('cleanup')
        revoke.assert_called_once_with(self.h.route(), PRIOR)
        self.assertTrue(pending.is_file())


class ProductionHandoffIntegration(ApprovalFixture):
    def setUp(self):
        super().setUp()
        self.original = self.snapshot()
        (self.control / 'ip-count.key').write_bytes(b'k' * 32)
        (self.parent / 'webhook').write_bytes(b'fixture-webhook')
        self.command('open', '--backup-root', str(self.root), '--merged-dir', str(self.out),
                     '--confirm-writers-stopped', '--operation-id', PRIOR)
        self.h, self.manifest = host(self.parent, self.control)
        self.before = hostlib.load(self.h.binding_path)
        self.work = phase1_writer.working_root(self.control, self.before) / 'work'
        pin = {k: self.before[k] for k in ('environment', 'owner', 'batch')}
        hostlib.save(self.h.policy, dict(pin, data_epoch=1))
        self.checkpoint = self.parent / 'point'
        route(self.h, 'blue', OLD)

    def transfer(self, before, after, operation):
        def routed():
            self.assertEqual(self.h.route(), after)
        output = io.StringIO()
        try:
            with redirect_stdout(output):
                guest.transfer(self.control, self.checkpoint, 'production', before['sha'], after['active_sha'],
                               before['owner'], before['batch'], before['prior_operation'], operation, routed)
        finally:
            points = [x for x in output.getvalue().splitlines() if x.startswith('CHECKPOINT ')]
            if points:
                self.point = json.loads(points[0][len('CHECKPOINT '):])
        return output.getvalue().strip().endswith('OPENED')

    def exercise(self, *, failed_preflight=False, failed_probe=False):
        click = b'{"key":"github-outbound","target":"fixture"}'
        def request(path):
            return json.dumps(get()).encode() if path == '/health' else get(path)
        def revoke(route, op):
            if hostlib.load(self.h.binding_path).get('operation_id') == op:
                self.command('hold', '--site-sha', route['active_sha'], '--if-operation', op)
        def probe(path):
            if failed_probe and path.startswith('/api/tasks'):
                return b'{"tasks":null}'
            return request(path)
        with patch.object(prod.Host, 'request', side_effect=probe), patch.object(prod.Host, 'transfer', side_effect=self.transfer), \
             patch.object(prod.Host, 'stop_helper'), patch.object(prod.Host, 'revoke_if_ours', side_effect=revoke):
            with self.running(OLD) as get:
                self.assertTrue(get()['writes_enabled'])
                get('/api/track', 'POST', 200, click)
                prod.execute('capture', self.h, INV)
            route(self.h, 'green', NEW)
            with self.running(NEW) as get:
                self.assertTrue(get()['maintenance'])
                get('/api/track', 'POST', 503, click)
                if failed_preflight:
                    with patch.object(phase1_recovery, 'preflight', side_effect=ValueError('incompatible desk')), \
                         self.assertRaisesRegex(ValueError, 'incompatible desk'):
                        prod.execute('apply', self.h, INV)
                elif failed_probe:
                    with self.assertRaisesRegex(ValueError, 'task API unavailable'):
                        prod.execute('apply', self.h, INV)
                else:
                    prod.execute('apply', self.h, INV)
                    get('/api/tasks?view=compact')
                prod.execute('capture', self.h, '8' * 32)
                prod.execute('apply', self.h, '8' * 32)
                held = failed_probe or failed_preflight
                self.assertIs(get()['maintenance'], held)
                self.assertIs(get()['writes_enabled'], not held)
                get('/api/track', 'POST', 503 if held else 200, click)
        after = hostlib.load(self.h.binding_path)
        self.assertEqual((after['owner'], after['batch'], after['data_ids']),
                         (self.before['owner'], self.before['batch'], self.before['data_ids']))
        self.assertEqual(self.snapshot(), self.original)
        verified = phase1_recovery.verify_backup(self.checkpoint, 'production', self.point['manifest_sha256'])
        self.assertEqual(verified['checkpoint'], self.point['checkpoint'])
        for root, count in ((self.work, 1 if held else 2), (self.checkpoint / 'state' / self.work.relative_to(self.control), 1)):
            with closing(sqlite3.connect((root / 'activity.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
                self.assertEqual(db.execute('SELECT target,total FROM link_click_targets').fetchall(), [('fixture', count)])

    def test_normal_main_release_keeps_the_same_files_and_real_application_writes(self):
        self.exercise()

    def test_real_gate_stays_held_after_candidate_preflight_failure(self):
        self.exercise(failed_preflight=True)

    def test_bad_business_response_revokes_only_the_new_grant(self):
        self.exercise(failed_probe=True)

    def test_unmarked_candidate_ddl_fails_on_a_copy_and_leaves_live_files_unchanged(self):
        def changed_schema(probe):
            with closing(sqlite3.connect(probe / 'work/activity.sqlite3')) as db:
                db.execute('CREATE TABLE incompatible(x)')
        route(self.h, 'green', NEW)
        with patch.object(phase1_recovery, 'preflight', side_effect=changed_schema), \
             self.assertRaisesRegex(ValueError, 'changed the database schema'):
            self.transfer(dict(sha=OLD, owner=self.before['owner'], batch=self.before['batch'], prior_operation=PRIOR),
                          self.h.route(), '7' * 32)
        self.assertFalse(hostlib.load(self.h.binding_path)['enabled'])
        self.assertEqual(guest.schema(self.work), guest.schema(self.checkpoint / 'state' / self.work.relative_to(self.control)))
        with closing(sqlite3.connect((self.work / 'activity.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_schema WHERE name='incompatible'").fetchone(), (0,))

    def test_guest_preserves_manual_hold_after_host_capture(self):
        self.command('hold')
        prior = hostlib.load(self.h.binding_path)
        with self.running(NEW) as get:
            self.assertTrue(get()['maintenance'])
            guest.transfer(self.control, self.checkpoint, 'production', OLD, NEW, self.before['owner'],
                           self.before['batch'], PRIOR, '7' * 32, lambda: None)
            self.assertTrue(get()['maintenance'])
            get('/api/track', 'POST', 503)
        self.assertEqual(prior, hostlib.load(self.h.binding_path))
        self.assertFalse(self.checkpoint.exists())

    def test_declared_migration_retires_old_grant_and_neither_revision_can_write(self):
        def request(path):
            self.assertEqual(path, '/health')
            return json.dumps(get()).encode()
        def docker_exec(*args):
            self.assertEqual(args[:7], ('docker', 'exec', 'fake', 'python', '-B', '/app/ops/phase1_gate.py', 'hold'))
            self.assertEqual(args[-4:], ('--site-sha', NEW, '--if-operation', PRIOR))
            self.command('hold', *args[-4:])
        hostlib.save(self.manifest, dict(action='migration', data_epoch=1))
        with patch.object(prod.Host, 'request', side_effect=request), \
             patch.object(prod.Host, 'container', return_value=dict(Id='fake')), \
             patch.object(hostlib, 'run', side_effect=docker_exec):
            with self.running(OLD) as get:
                prod.execute('capture', self.h, INV)
            route(self.h, 'green', NEW)
            with self.running(NEW) as get:
                prod.execute('apply', self.h, INV)
                self.assertTrue(get()['maintenance'])
                get('/api/track', 'POST', 503)
        with self.running(OLD) as previous:
            self.assertTrue(previous()['maintenance'])
            previous('/api/track', 'POST', 503)
        self.assertFalse(self.checkpoint.exists())
        self.assertFalse(hostlib.load(self.h.binding_path)['enabled'])
