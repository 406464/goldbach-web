"""#194: a late accepted CI v4 verdict on a task closed by catalogue reorg settles
with the frozen task points instead of being discarded as superseded; closures
caused by a competing canonical proof keep the supersede behavior."""

import json
import tempfile
import unittest
from pathlib import Path

from deploy.web.control_plane.store import PlatformStore

TASK = "L-goldbach-late-a"
MODULE = "Conjectures.Goldbach.LateA"


class LateAcceptedSettleTests(unittest.TestCase):
    def _store_with_running_job(self, closed_status, closed_reason):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = PlatformStore(Path(tmp.name) / "state")
        self.addCleanup(store.close)
        with store._tx():
            store._conn.execute("INSERT INTO actors(id,handle,created_at) VALUES(1,'alice',0)")
        store.create_tasks(
            desk="goldbach",
            items=[{
                "id": TASK,
                "module": MODULE,
                "statement": "1 + 1 = 2",
                "plain_statement": {"zh": "A", "en": "A"},
            }],
            actor={"actor_id": 1, "handle": "alice"},
            skip_lean_check=True,
        )
        with store._tx():
            conn = store._conn
            conn.execute(
                "INSERT OR IGNORE INTO desks(slug,title_zh,title_en,created_at)"
                " VALUES('goldbach','goldbach','goldbach',0)"
            )
            conn.execute(
                "INSERT INTO submissions(id,desk,task_id,kind,module,entry_file,actor_id,handle,"
                "bundle_sha256,file_count,total_bytes,files_json,created_at) "
                "VALUES('s1','goldbach',?,'prove',?,'E.lean',1,'alice',?,1,3,'{}',?)",
                (TASK, MODULE, "b" * 64, 1000),
            )
            conn.execute(
                "INSERT INTO jobs(id,kind,desk,target_id,payload_json,state,ci_backend,created_at) "
                "VALUES('j1','verify','goldbach','s1',?,'running','v4',?)",
                (json.dumps({"desk": "goldbach", "task_id": TASK, "kind": "prove"}), 1000),
            )
            conn.execute(
                "UPDATE tasks SET status=?, closed_reason=?, updated_at=? WHERE id=?",
                (closed_status, closed_reason, 1010, TASK),
            )
        return store

    def _complete_accepted(self, store):
        return store.apply_ci_v4_event({
            "event_id": "e1",
            "event_type": "completed",
            "job_id": "j1",
            "verdict": "accepted",
            "diagnostic": "",
            "manifest": {"rests_on": [], "defs": []},
            "elapsed_ms": 5,
        })

    def _submission_row(self, store):
        return store._conn.execute(
            "SELECT state, points_awarded FROM submissions WHERE id='s1'"
        ).fetchone()

    def _task_row(self, store):
        return store._conn.execute(
            "SELECT status, closed_reason, canonical_submission_id FROM tasks WHERE id=?",
            (TASK,),
        ).fetchone()

    def test_reorg_closed_task_settles_late_accepted_with_frozen_points(self):
        store = self._store_with_running_job("closed", "cut_inactive")
        self._complete_accepted(store)
        sub = self._submission_row(store)
        self.assertEqual(sub["state"], "accepted")
        self.assertGreater(sub["points_awarded"], 0)
        # The closed task row is untouched: no canonical proof or state rewrite.
        task = self._task_row(store)
        self.assertEqual(task["status"], "closed")
        self.assertEqual(task["closed_reason"], "cut_inactive")
        self.assertIsNone(task["canonical_submission_id"])

    def test_competing_proof_closure_still_supersedes(self):
        store = self._store_with_running_job("proved", "")
        self._complete_accepted(store)
        sub = self._submission_row(store)
        self.assertEqual(sub["state"], "superseded")
        self.assertEqual(sub["points_awarded"], 0)
        task = self._task_row(store)
        self.assertEqual(task["status"], "proved")
        self.assertIsNone(task["canonical_submission_id"])


if __name__ == "__main__":
    unittest.main()