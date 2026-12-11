"""Check production operator identity and the independent database target pin."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ops import switch_core_database as switch
from ops.postgres_core import workspace


class SwitchIdentityTests(unittest.TestCase):
    def test_production_requires_matching_runtime_hold_and_state(self):
        with TemporaryDirectory() as folder:
            state = Path(folder).resolve()
            work = state / "work"
            work.mkdir()
            (work / "workspace.json").write_text("{}")
            hold = switch.phase1_writer.manual_hold_path(state, "production")
            sha = "a" * 40

            @contextmanager
            def held(_, environment):
                self.assertEqual(environment, "production")
                yield state, {"environment": environment}

            args = ["switch", "--environment", "production", "--state-dir", folder, "--to", "postgresql"]
            with patch.dict(os.environ, {"WEB_ENV": "production", "SITE_SHA": sha, "STATE_DIRECTORY": folder}), \
                    patch("sys.argv", args), patch.object(switch.phase1_writer, "maintenance", held), \
                    patch.object(switch.phase1_recovery, "candidate") as candidate:
                with self.assertRaisesRegex(ValueError, "maintenance hold"):
                    switch.main()
                for receipt in ({"environment": "production"},
                                {"environment": "staging", "site_revision": sha},
                                {"environment": "production", "site_revision": "b" * 40}):
                    hold.write_text(json.dumps(receipt))
                    with self.assertRaisesRegex(ValueError, "SITE_SHA"):
                        switch.main()
                with patch.dict(os.environ, WEB_ENV="staging"), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    switch.main()
                with patch.dict(os.environ, STATE_DIRECTORY=str(work)), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    switch.main()
                candidate.assert_not_called()
                hold.write_text(json.dumps({"environment": "production", "site_revision": sha}))
                with redirect_stdout(StringIO()):
                    switch.main()
                candidate.assert_called_once_with(state, state, {"environment": "production"}, backend="postgresql")


class OperatorConnectionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.owner = self.root / "owner"
        self.web = self.root / "core-postgres"
        self.target = self.root / "target"
        self.enterContext(patch.dict(os.environ, WEB_ENV="production", CREDENTIALS_DIRECTORY=folder.name))
        self.enterContext(patch.object(workspace, "TARGET_FILE", self.target))
        self.enterContext(patch.object(workspace, "OWNER_FILE", self.owner))
        self.dsn = "host=rds.test port=5432 dbname=core sslmode=verify-full"
        self.web.write_text(self.dsn + " user=app")
        self.owner.write_text(self.dsn + " user=migrator")
        self.profile = dict(environment="production", host="rds.test", port=5432, dbname="core")

    def test_missing_profile_wrong_environment_and_wrong_dsn_fail_before_connect(self):
        with patch("psycopg.connect") as connect:
            with self.assertRaises(FileNotFoundError), workspace.operator_connections("production"):
                self.fail("missing pin")
            self.target.write_text(json.dumps(dict(self.profile, environment="staging")))
            with self.assertRaisesRegex(ValueError, "environment"), workspace.operator_connections("production"):
                self.fail("wrong environment")
            self.target.write_text(json.dumps(self.profile))
            for field, value in (("host", "other.test"), ("port", "5433"), ("dbname", "analytics"),
                                 ("sslmode", "prefer")):
                self.owner.write_text(self.dsn + f" user=migrator {field}={value}")
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "approved TCP endpoint"):
                    with workspace.operator_connections("production"):
                        self.fail("wrong target")
            connect.assert_not_called()

    @unittest.skipUnless(os.environ.get("GOLDBACH_TEST_POSTGRES"), "requires disposable PostgreSQL")
    def test_sessions_share_database_and_release_probe_lock(self):
        import psycopg
        dsn = os.environ["GOLDBACH_TEST_POSTGRES"]
        self.web.write_text(dsn)
        self.owner.write_text(dsn)
        with patch.dict(os.environ, WEB_ENV="staging"):
            with workspace.operator_connections("staging") as (app, migration):
                database = app.info.dbname
                self.assertEqual(database, migration.info.dbname)
                self.assertEqual(app.pgconn.transaction_status, psycopg.pq.TransactionStatus.IDLE)
            from psycopg.conninfo import make_conninfo
            self.owner.write_text(make_conninfo(dsn, dbname="template1" if database != "template1" else "postgres"))
            with self.assertRaisesRegex(ValueError, "databases differ"), workspace.operator_connections("staging"):
                self.fail("accepted two different databases")

