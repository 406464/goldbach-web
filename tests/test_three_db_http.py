"""Run the existing signed submission flows against the migrated Web application."""
import base64
from contextlib import closing
import hashlib
import json
import os
import sqlite3
import threading
from unittest.mock import patch

from ops.prepare_sqlite_3db import prepare
from ops.sqlite_3db import files

if __package__:
    from . import test_control_plane_integration as control
    from .test_sqlite_3db_migration import SnapshotFixture
else:
    import test_control_plane_integration as control
    from test_sqlite_3db_migration import SnapshotFixture


class ThreeDatabaseHTTPTests(SnapshotFixture):
    _req = control.ControlPlaneIntegrationTests._req

    def setUp(self):
        super().setUp()
        self.work = self.parent / "work"
        self.state_dir = self.parent / "live-state"
        self.state_dir.mkdir()
        (self.state_dir / "ip-count.key").write_bytes(b"k" * 32)
        creds = self.parent / "credentials"
        creds.mkdir()
        (creds / "webhook").write_bytes(b"test-webhook-secret")
        (creds / "staging-basic").write_bytes(b"stage:pass123")
        self.basic_header = "Basic " + base64.b64encode(b"stage:pass123").decode()
        self._ci_v4_token = "test-ci-v4-secret-token"
        self._v4_evt_seq = 0
        self.events = []
        self.seed_mod = "Conjectures.Goldbach.SnapshotExisting"
        self.seed_sha = "1" * 64
        snapshot = self.graph.parent
        gap = json.loads((control.REPO_ROOT / "tests/fixtures/gaps.json").read_bytes())["gaps"][0]
        (snapshot / "gaps.json").write_text(json.dumps({"gaps": [gap]}))
        (snapshot / "problems.json").write_text("{}")
        (snapshot / "history.json").write_text("[]")
        (snapshot / "revision").write_text("a" * 40)
        (snapshot / "verified-imports.json").write_text(json.dumps({self.seed_mod: self.seed_sha}))
        with closing(sqlite3.connect(self.platform)) as db, db:
            db.execute("UPDATE desks SET visibility='reserve' WHERE slug!='goldbach'")
            db.execute("""INSERT INTO routes(desk,id,title_zh,title_en,created_at)
                          VALUES('goldbach','correlation','相关','Correlation',1)""")
            db.execute("""INSERT INTO tasks(id,desk,module,file,statement,statement_sha256,
                             origin,opened_at,created_at,updated_at)
                          VALUES(?,'goldbach',?,?,?,?,'seed',1,1,1)""",
                       (gap["id"], gap["module"], gap["file"], gap["statement"],
                        hashlib.sha256(gap["statement"].encode()).hexdigest()))
        with closing(sqlite3.connect(self.paths["verdicts"])) as db, db:
            db.execute("INSERT INTO goldbach_task_openings VALUES(?,1)", (gap["id"],))
        self.migrate()
        self.before = self.snapshot()
        prepare(self.out, self.work)

        env = patch.dict(os.environ, {
            "DATA_ROOT": str(snapshot.parent), "STATE_DIRECTORY": str(self.state_dir),
            "CREDENTIALS_DIRECTORY": str(creds), "RELEASE_ROOT": str(self.parent),
            "WEB_ENV": "staging", "SITE_SHA": "b" * 40, "PUBLIC_ORIGIN": "http://127.0.0.1",
            "GOLDBACH_STATIC_CDN": "0", "GOLDBACH_IMAGE_CDN": "0",
            "GOLDBACH_CI_V4_TOKEN": self._ci_v4_token, "GOLDBACH_CI_V4_URL": "http://127.0.0.1:1",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.rt = control._load_runtime_module()
        handler = self.rt._load_site(snapshot, self.work)
        self.addCleanup(self.rt.current_app.stop_background_threads)
        # The tests deliver signed worker responses directly over HTTP.
        self.rt.current_app.CONTROL_PLANE.ci_v4_dispatcher.stop()
        self.rt.request_handler = lambda: handler
        server = self.rt.Server(("127.0.0.1", 0), None)
        self.addCleanup(server.server_close)
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)

    def _post_v4_webhook(self, path, payload):
        payload = dict(payload, event_id=f"three-db-{len(self.events)}")
        self.events.append((path, payload))
        return control.ControlPlaneIntegrationTests._post_v4_webhook(self, path, payload)

    def tearDown(self):
        self.assertEqual(self.before, self.snapshot())
        self.assertEqual(files.digest(self.graph), files.digest(self.work / "fact-graph.sqlite"))
        self.assertEqual(list(self.state_dir.rglob("*.sqlite3")), [])
        self.assertEqual((self.state_dir / "ip-count.key").read_bytes(), b"k" * 32)
        for filename in ("goldbach.sqlite3", "activity.sqlite3"):
            with self.connection(filename) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def connection(self, filename):
        return closing(sqlite3.connect((self.work / filename).as_uri() + "?mode=ro", uri=True))

    def replay_events(self):
        for path, payload in self.events:
            status, _, body = control.ControlPlaneIntegrationTests._post_v4_webhook(self, path, payload)
            self.assertEqual(status, 200, body)
            self.assertTrue(json.loads(body)["duplicate"])

    def check_callbacks(self, commit):
        self.replay_events()
        with self.connection("goldbach.sqlite3") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM ci_v4_events").fetchone()[0], len(self.events))
            self.assertEqual(db.execute("SELECT desk,state FROM jobs").fetchall(), [("goldbach", "completed")])
            self.assertEqual(db.execute("SELECT desk,state FROM submissions").fetchall(), [("goldbach", "accepted")])
            self.assertEqual(db.execute("SELECT desk,status FROM tasks WHERE status='proved'").fetchall(),
                             [("goldbach", "proved")])
            self.assertEqual(db.execute("SELECT desk,archived_commit_sha FROM verified_proofs").fetchall(),
                             [("goldbach", commit)])
            self.assertEqual(db.execute("SELECT desk FROM verdicts").fetchall(), [("goldbach",)])
            entry, file_hash = db.execute("SELECT entry_file,entry_sha256 FROM verified_proofs").fetchone()
            self.assertEqual(files.digest(self.state_dir / "control-plane/proofs" / entry), file_hash)

    def test_native_submission_and_signed_completion(self):
        control.ControlPlaneIntegrationTests.test_03_pull_worker_proof_bridges_to_original_desk_and_verified_imports(self)
        self.check_callbacks("a" * 40)

    def test_dynamic_desk_upload_and_signed_completion(self):
        control.ControlPlaneIntegrationTests.test_07_legacy_goldbach_cli_submits_dynamic_task_via_desk_upload(self)
        self.check_callbacks("b" * 40)
        with self.connection("goldbach.sqlite3") as db:
            self.assertEqual(db.execute("SELECT desk,verdict,published_sha FROM goldbach_leases").fetchall(),
                             [("goldbach", "ACCEPTED", "b" * 40)])

    def test_signed_rejection_preserves_history(self):
        control.ControlPlaneIntegrationTests.test_v3_rejected_verdict_and_16digit_run_id_surface_in_records(self)
        self.replay_events()
        with self.connection("goldbach.sqlite3") as db:
            self.assertEqual(db.execute("SELECT desk,state FROM submissions").fetchall(), [("goldbach", "rejected")])
            self.assertEqual(db.execute("SELECT count(*) FROM verified_proofs").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM verdicts WHERE desk='goldbach'").fetchone(), (2,))
            self.assertEqual(db.execute("SELECT count(*) FROM ci_v4_events").fetchone(), (1,))

    def test_task_edits_and_display_lease_release(self):
        control.ControlPlaneIntegrationTests.test_09_close_reopen_patch_and_hydrate_sync_to_original_desk(self)
        with self.connection("goldbach.sqlite3") as db:
            released = db.execute("SELECT count(*) FROM goldbach_leases WHERE released_at IS NOT NULL").fetchone()
            self.assertEqual(released, (1,))
            self.assertEqual(db.execute("SELECT count(*) FROM core_outbox WHERE processed_at IS NULL").fetchone(), (0,))
            expected = db.execute("SELECT desk,id,task_rev,status FROM tasks ORDER BY id").fetchall()
        with self.connection("activity.sqlite3") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM task_display_leases").fetchone(), (0,))
            fences = db.execute("SELECT desk,gap,task_rev,status FROM task_fences ORDER BY gap").fetchall()
            self.assertEqual(fences, expected)
