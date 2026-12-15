"""Contract tests for the ProofMesh score-report receiver (deploy/proofmesh_receiver.py).

Covers the #540-shaped channel: signature verification (raw hex HMAC-SHA256
plus replay window), body validation, server-authoritative award planning
(deterministic largest-remainder split), point_adjustments idempotency with
login-carried handles, and the pending/no_credit/posted status mapping.
"""

import hashlib
import hmac
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "deploy") not in sys.path:
    sys.path.insert(0, str(ROOT / "deploy"))

from deploy import credit_points, proofmesh_receiver as receiver
from deploy.web.handler_get import GetRoutesMixin
from deploy.web.handler_post import PostRoutesMixin

ROUTE_SECRET = b"route-test-secret-32-bytes-long!!"
STATUS_PATH = "/api/internal/proofmesh/credit-status"

SECRET = b"unit-test-secret-32-bytes-min!!"
RECEIVER_PATH = "/api/internal/proofmesh/distributions"
NOW = 1_765_756_800

BATCH = {
    "desk": "D1",
    "gap": "L-g1",
    "submission_id": "S1",
    "run_id": 42,
    "version": 1,
    "total": 100,
    "members": [
        {"uid": 101, "login": "alice", "weight": 2},
        {"uid": 102, "login": "bob", "weight": 1},
        {"uid": 103, "login": "carol", "weight": 1},
    ],
}


def sign(raw: bytes, unix_time: int = NOW) -> str:
    return hmac.new(
        SECRET, receiver.signature_message("POST", RECEIVER_PATH, str(unix_time), raw), hashlib.sha256
    ).hexdigest()


class ProofMeshReceiverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = credit_points.open_verdicts(Path(self.tmp.name) / "verdicts.sqlite3")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_signature_roundtrip_and_rejects(self):
        raw = json.dumps(BATCH).encode("utf-8")
        good = sign(raw)
        self.assertTrue(
            receiver.verify_signature(SECRET, "POST", RECEIVER_PATH, str(NOW), raw, good, NOW)
        )
        self.assertFalse(
            receiver.verify_signature(SECRET, "POST", RECEIVER_PATH, str(NOW), raw + b"x", good, NOW)
        )
        self.assertFalse(
            receiver.verify_signature(b"x" + SECRET, "POST", RECEIVER_PATH, str(NOW), raw, good, NOW)
        )
        self.assertFalse(
            receiver.verify_signature(SECRET, "POST", RECEIVER_PATH, str(NOW - 301), raw, good, NOW)
        )
        self.assertFalse(
            receiver.verify_signature(SECRET, "POST", RECEIVER_PATH, "not-a-number", raw, good, NOW)
        )
        self.assertFalse(
            receiver.verify_signature(SECRET, "POST", RECEIVER_PATH, str(NOW), raw, "", NOW)
        )

    def test_parse_batch_validation(self):
        parsed = receiver.parse_batch(BATCH)
        self.assertEqual(parsed["run_id"], 42)
        self.assertEqual(len(parsed["members"]), 3)
        broken = dict(BATCH, desk="")
        with self.assertRaises(ValueError):
            receiver.parse_batch(broken)
        broken = dict(BATCH, total=-1)
        with self.assertRaises(ValueError):
            receiver.parse_batch(broken)
        duplicate = dict(BATCH, members=[BATCH["members"][0], BATCH["members"][0]])
        with self.assertRaises(ValueError):
            receiver.parse_batch(duplicate)
        zero_weight = dict(
            BATCH, members=[dict(BATCH["members"][0], weight=0), BATCH["members"][1]]
        )
        with self.assertRaises(ValueError):
            receiver.parse_batch(zero_weight)

    def test_plan_awards_is_deterministic_and_sums_to_total(self):
        self.assertEqual(
            receiver.plan_awards(receiver.parse_batch(BATCH)), [(101, 50), (102, 25), (103, 25)]
        )
        tie = receiver.parse_batch(
            dict(BATCH, total=10, members=[{"uid": 101, "login": "a", "weight": 1},
                                           {"uid": 102, "login": "b", "weight": 1},
                                           {"uid": 103, "login": "c", "weight": 1}])
        )
        awards = receiver.plan_awards(tie)
        self.assertEqual(sum(points for _, points in awards), 10)
        self.assertEqual(awards, [(101, 4), (102, 3), (103, 3)])
        self.assertEqual(receiver.plan_awards(receiver.parse_batch(dict(BATCH, total=0))), [])

    def test_apply_awards_is_idempotent_and_reports_status(self):
        batch = receiver.parse_batch(BATCH)
        awards = receiver.plan_awards(batch)
        first = receiver.apply_awards(self.conn, batch, awards, NOW, 101, "alice")
        self.assertEqual(first, awards)
        replay = receiver.apply_awards(self.conn, batch, awards, NOW, 101, "alice")
        self.assertEqual(first, replay)
        rows = self.conn.execute("SELECT COUNT(*) FROM point_adjustments").fetchone()[0]
        self.assertEqual(rows, 3)
        handles = [
            row[0]
            for row in self.conn.execute(
                "SELECT handle FROM point_adjustments ORDER BY github_uid"
            )
        ]
        self.assertEqual(handles, ["alice", "bob", "carol"])
        run_ids = [
            row[0]
            for row in self.conn.execute(
                "SELECT run_id FROM point_adjustments ORDER BY github_uid"
            )
        ]
        # Owner row carries the batch run_id (audit link); per-UID rows stay NULL
        # so the UNIQUE index does not collide across the cluster split.
        self.assertEqual(run_ids, [42, None, None])
        status = receiver.credit_status(self.conn, batch)
        self.assertEqual(status["status"], "posted")
        self.assertEqual(
            status["awards"],
            [{"uid": 101, "points": 50}, {"uid": 102, "points": 25}, {"uid": 103, "points": 25}],
        )
        self.assertEqual(receiver.credit_status(self.conn, dict(batch, desk="D2"))["status"], "unknown")

    def test_batch_status_maps_existing_credit_reasons(self):
        batch = receiver.parse_batch(BATCH)
        with patch.object(credit_points, "existing_credit_reason", return_value=None):
            self.assertEqual(receiver.batch_status(self.conn, batch, NOW), "posted")
        with patch.object(
            credit_points,
            "existing_credit_reason",
            return_value="run is ACCEPTED in a shared reward pool awaiting settlement",
        ):
            self.assertEqual(receiver.batch_status(self.conn, batch, NOW), "pending")
        with patch.object(
            credit_points,
            "existing_credit_reason",
            return_value="account already holds posted shared-reward points for this pool",
        ):
            self.assertEqual(receiver.batch_status(self.conn, batch, NOW), "no_credit")


    def test_signing_key_provision_lookup_rotate(self):
        first = receiver.provision_signing_key(self.conn, 101, NOW, secret="fixed-secret")
        self.assertEqual(first, "fixed-secret")
        self.assertEqual(receiver.lookup_signing_secret(self.conn, 101), b"fixed-secret")
        rotated = receiver.provision_signing_key(self.conn, 101, NOW + 1)
        self.assertNotEqual(rotated, "fixed-secret")
        self.assertEqual(len(rotated), 43)
        self.assertEqual(receiver.lookup_signing_secret(self.conn, 101), rotated.encode("utf-8"))
        self.assertIsNone(receiver.lookup_signing_secret(self.conn, 999))


class _FakeHandler:
    """Minimal request surface so the route methods run without a socket."""

    def __init__(self, db_path, path, headers, raw=b""):
        self.APP = SimpleNamespace(ADMIN_DB_PATH=str(db_path))
        self.path = path
        self.headers = headers
        self.rfile = io.BytesIO(raw)
        self._body_consumed = False
        self.replies = []

    def reply(self, status, body):
        self.replies.append((status, body))
        return body

    def client_ip(self):
        return "127.0.0.1"


def _signed_headers(method, path, raw, secret=ROUTE_SECRET, uid=101, unix_time=None):
    unix_time = int(time.time()) if unix_time is None else unix_time
    return {
        "Content-Length": str(len(raw)),
        "X-PM-Uid": str(uid),
        "X-PM-Time": str(unix_time),
        "X-PM-Signature": hmac.new(
            secret, receiver.signature_message(method, path, str(unix_time), raw), hashlib.sha256
        ).hexdigest(),
    }


class ProofMeshRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "verdicts.sqlite3"
        conn = credit_points.open_verdicts(self.db_path)
        receiver.provision_signing_key(conn, 101, NOW, secret=ROUTE_SECRET.decode("utf-8"))
        # batch_status consults the desk first-solution rule, which needs the
        # lease/target tables present (production verdicts DB has them via the
        # desk schema; open_verdicts only creates point_adjustments).
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS goldbach_leases (
                run_id INTEGER, gap TEXT, target TEXT, kernel_verified_at INTEGER,
                finished_at INTEGER, kind TEXT, verdict TEXT, reward_pool_id INTEGER,
                github_uid INTEGER
            );
            CREATE TABLE IF NOT EXISTS goldbach_resolution_targets (gap TEXT);
            """
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_post_route_lands_posted_and_get_route_reads_it_back(self):
        raw = json.dumps(BATCH).encode("utf-8")
        path = "/api/internal/proofmesh/distributions"
        post = _FakeHandler(self.db_path, path, _signed_headers("POST", path, raw), raw)
        PostRoutesMixin.proofmesh_distributions_post(post)
        self.assertEqual(post.replies[0][0], 200)
        self.assertEqual(json.loads(post.replies[0][1])["status"], "posted")
        get_path = STATUS_PATH + "?desk=D1&submission_id=S1"
        get = _FakeHandler(self.db_path, get_path, _signed_headers("GET", STATUS_PATH, b""))
        GetRoutesMixin.proofmesh_credit_status_get(get)
        self.assertEqual(get.replies[0][0], 200)
        status = json.loads(get.replies[0][1])
        self.assertEqual(status["status"], "posted")
        self.assertEqual(
            status["awards"],
            [{"uid": 101, "points": 50}, {"uid": 102, "points": 25}, {"uid": 103, "points": 25}],
        )

    def test_post_route_rejects_bad_signature_and_unknown_signer(self):
        raw = json.dumps(BATCH).encode("utf-8")
        path = "/api/internal/proofmesh/distributions"
        bad = _FakeHandler(self.db_path, path, _signed_headers("POST", path, raw, secret=b"x"), raw)
        PostRoutesMixin.proofmesh_distributions_post(bad)
        self.assertEqual(bad.replies[0][0], 401)
        unknown = _FakeHandler(self.db_path, path, _signed_headers("POST", path, raw, uid=999), raw)
        PostRoutesMixin.proofmesh_distributions_post(unknown)
        self.assertEqual(unknown.replies[0][0], 401)

    def test_get_route_rejects_missing_params_and_bad_signature(self):
        get = _FakeHandler(self.db_path, STATUS_PATH, _signed_headers("GET", STATUS_PATH, b""))
        GetRoutesMixin.proofmesh_credit_status_get(get)
        self.assertEqual(get.replies[0][0], 400)
        bad = _FakeHandler(
            self.db_path,
            STATUS_PATH + "?desk=D1&submission_id=S1",
            _signed_headers("GET", STATUS_PATH, b"", secret=b"x"),
        )
        GetRoutesMixin.proofmesh_credit_status_get(bad)
        self.assertEqual(bad.replies[0][0], 401)


if __name__ == "__main__":
    unittest.main()
