"""The staging deployment hook must never turn a periodic poll into an open command."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ops.compose import staging_handoff as handoff
from ops.compose.three_db_handoff import save


OLD, NEW, OWNER = '1' * 40, '2' * 40, '3' * 40
BATCH, PRIOR, INV = '4' * 32, '5' * 32, '6' * 32


class StagingHandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.host = handoff.Host(root / 'compose', root / 'site', root / 'policy.json', root / 'run')
        self.host.runtime.mkdir()
        manifest = self.host.compose / 'releases' / NEW / 'ops/compose/three-db-release.json'
        manifest.parent.mkdir(parents=True)
        save(manifest, dict(data_epoch=1, action='reuse'))
        self.host.state.mkdir(parents=True)
        (self.host.compose / 'receipt').mkdir(parents=True)
        (self.host.compose / 'control.lock').touch()
        self.pin = dict(environment='staging', owner=OWNER, batch=BATCH)
        self.binding = self.host.state / 'phase1-staging-writer.json'
        save(self.host.policy, self.pin)
        save(self.host.state / 'phase1-staging-origin.json', self.pin)
        self.grant()
        self.route('blue', OLD)
        self.probe = self.mock('health')
        self.body = self.mock('request', side_effect=lambda p: b'<html>Home</html>' if p == '/' else b'{"tasks":[]}')
        self.xfer = self.mock('transfer', side_effect=self.moved)
        self.stop = self.mock('stop_helper')
        self.revoke = self.mock('revoke_if_ours')

    def mock(self, name, **kw):
        p = patch.object(handoff.Host, name, **kw)
        self.addCleanup(p.stop)
        return p.start()

    def grant(self, **overrides):
        doc = dict(self.pin, version=2, enabled=True, site_revision=OLD, operation_id=PRIOR)
        save(self.binding, dict(doc, **overrides))

    def moved(self, before, after, op):
        self.grant(site_revision=NEW, operation_id=op)
        return True

    def route(self, slot, sha, **kw):
        active = self.host.compose / 'active.sock'
        active.unlink(missing_ok=True)
        active.symlink_to(slot + '/site.sock')
        r = self.host.compose / 'receipt'
        save(r / (slot + '.json'), dict(sha=sha))
        save(r / 'status.json', dict(dict(branch='dev', active_slot=slot, active_sha=sha,
                                                  previous_sha=OLD, hold_sha=None, failed_sha=None), **kw))

    def hook(self, action, invocation=INV):
        return handoff.execute(action, self.host, invocation)

    def deploy(self):
        self.hook('capture')
        self.route('green', NEW)
        self.hook('apply')

    def test_success_repeated_poll_and_restart_do_not_touch_grant(self):
        self.deploy()
        self.hook('apply')
        self.hook('cleanup')
        self.hook('capture', 'a' * 32)
        self.hook('apply', 'a' * 32)
        self.xfer.assert_called_once()
        self.revoke.assert_not_called()
        self.assertEqual(handoff.load(self.binding)['site_revision'], NEW)

    def test_manual_maintenance_before_deploy_is_preserved(self):
        self.grant(enabled=False)
        self.deploy()
        self.xfer.assert_not_called()
        self.assertFalse(handoff.load(self.binding)['enabled'])

    def test_explicit_hold_or_new_operation_after_capture_is_preserved(self):
        for kw in (dict(enabled=False), dict(operation_id='a' * 32), dict(sealing=True), dict(batch='b' * 32)):
            with self.subTest(kw=kw):
                self.grant()
                self.route('blue', OLD)
                self.hook('capture')
                self.route('green', NEW)
                self.grant(**kw)
                self.hook('apply')
        self.xfer.assert_not_called()

    def test_rollback_failure_wrong_invocation_and_repeat_poll_never_open(self):
        for opts, slot, sha, inv in ((dict(hold_sha=NEW),'green',NEW,INV),
                                    (dict(failed_sha=NEW),'green',NEW,INV),
                                    ({},'green',NEW,'a' * 32), ({},'blue',OLD,INV)):
            with self.subTest(opts=opts, inv=inv):
                self.route('blue', OLD)
                self.hook('capture')
                self.route(slot, sha, **opts)
                self.hook('apply', inv)
        self.xfer.assert_not_called()

    def test_other_batch_environment_or_disabled_policy_cannot_open(self):
        for kw in (dict(environment='production'), dict(batch='0' * 32), dict(owner='b' * 40)):
            self.grant(**kw)
            self.route('blue', OLD)
            self.deploy()
        self.host.policy.unlink()
        self.route('blue', OLD)
        self.grant()
        self.deploy()
        self.xfer.assert_not_called()

    def test_failures_keep_evidence_and_revoke_only_current_operation(self):
        self.body.side_effect = RuntimeError('probe failed')
        with self.assertRaises(RuntimeError):
            self.deploy()
        op = self.xfer.call_args.args[-1]
        self.assertEqual(self.revoke.call_args.args[-1], op)
        self.stop.assert_called_once_with(op)
        self.assertFalse((self.host.compose / 'staging-handoff-pending.json').exists())

    def test_interrupted_helper_is_cleaned_without_a_new_open(self):
        op = '7' * 32
        pending = self.host.compose / 'staging-handoff-pending.json'
        save(pending, dict(operation=op, route=self.host.route()))
        self.hook('cleanup')
        self.stop.assert_called_once_with(op)
        self.revoke.assert_called_once_with(self.host.route(), op)
        self.xfer.assert_not_called()

    def test_reject_changed_lineage_and_wrong_branch(self):
        self.hook('capture')
        self.route('green', NEW, previous_sha=OWNER)
        with self.assertRaises(ValueError):
            self.hook('apply')
        self.route('green', NEW, branch='main')
        with self.assertRaises(ValueError):
            self.hook('capture')
        self.xfer.assert_not_called()

    def test_real_recovery_health_response_does_not_require_maintenance_only_field(self):
        self.body.side_effect = None
        self.body.return_value = json.dumps(dict(status='ok', environment='staging', active_slot='blue',
            site_revision=OLD, maintenance=False, writes_enabled=True, mode='three-db-readwrite')).encode()
        # Exercise the actual implementation separately from the control-flow mocks.
        REAL_HEALTH(self.host, self.host.route(), True)
        self.body.return_value = self.body.return_value.replace(b'staging', b'production')
        with self.assertRaises(ValueError):
            REAL_HEALTH(self.host, self.host.route(), True)


REAL_HEALTH = handoff.Host.health
