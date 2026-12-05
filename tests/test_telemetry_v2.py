import ipaddress
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))

import desk as desk_mod
from presence import SitePresence
from web import logging_util, metrics as metrics_mod, storage


class TelemetryAndLoggingV2Tests(unittest.TestCase):
    def test_metrics_route_groups_latency_buckets_and_cache_db_stats(self):
        m = metrics_mod.Metrics()
        m.record("GET", "/", 200, latency_ms=4.2)
        m.record("GET", "/api/overview", 200, latency_ms=25.0)
        m.record("POST", "/api/desk/submit-direct", 200, latency_ms=140.0)
        m.record("POST", "/api/verdict", 503, latency_ms=1250.0)
        m.record("GET", "/internal/ops/actor", 403, latency_ms=2.0)
        m.record_sqlite_error()

        snap = m.snapshot(cache_stats={"snapshot_hits": 9, "snapshot_misses": 1})
        self.assertEqual(set(snap["requests"]["by_endpoint"]), {"/api/presence", "/api/track", "/health", "other"})
        groups = snap["requests"]["by_route_group"]
        self.assertEqual(groups["html"], 1)
        self.assertEqual(groups["overview"], 1)
        self.assertEqual(groups["desk_write"], 1)
        self.assertEqual(groups["verdict"], 1)
        self.assertEqual(groups["ops"], 1)
        self.assertEqual(snap["latency_ms"]["count"], 5)
        self.assertEqual(snap["latency_ms"]["buckets"]["<=10"], 2)
        self.assertEqual(snap["latency_ms"]["buckets"]["<=50"], 1)
        self.assertEqual(snap["latency_ms"]["buckets"]["<=200"], 1)
        self.assertEqual(snap["latency_ms"]["buckets"][">1000"], 1)
        self.assertEqual(snap["db"]["sqlite_errors"], 1)
        self.assertEqual(snap["cache"]["snapshot_hits"], 9)

    def test_daily_bucketed_pv_uv_and_expanded_track_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "verdicts.sqlite3"
            pv_db, _, ip_key, clicks_db = storage.init_telemetry_stores(db)
            day1 = 1_760_000_000  # fixed UTC timestamp
            day2 = day1 + 86400

            ip1 = ipaddress.ip_address("198.51.100.1")
            ip2 = ipaddress.ip_address("198.51.100.2")
            storage.record_page_view(pv_db, ip_key, ip1, now=day1)
            storage.record_page_view(pv_db, ip_key, ip1, now=day1 + 10)
            storage.record_page_view(pv_db, ip_key, ip2, now=day1 + 20)
            storage.record_page_view(pv_db, ip_key, ip1, now=day2)

            storage.record_link_click(clicks_db, "copy-home-prompt", now=day1)
            storage.record_link_click(clicks_db, "copy-home-prompt", now=day1 + 5)
            storage.record_link_click(clicks_db, "copy-lemma-prompt", now=day2)

            totals = storage.read_link_clicks(clicks_db)
            self.assertEqual(totals["copy-home-prompt"], 2)
            self.assertEqual(totals["copy-lemma-prompt"], 1)
            self.assertEqual(totals["js-error"], 0)

            daily = storage.read_daily_telemetry(pv_db, clicks_db, days=7, now=day2)
            self.assertEqual(len(daily), 2)
            self.assertEqual(daily[0]["day"], storage.utc_day(day2))
            self.assertEqual(daily[0]["page_views"], 1)
            self.assertEqual(daily[0]["unique_ips"], 1)
            self.assertEqual(daily[0]["clicks"], {"copy-lemma-prompt": 1})
            self.assertEqual(daily[1]["day"], storage.utc_day(day1))
            self.assertEqual(daily[1]["page_views"], 3)
            self.assertEqual(daily[1]["unique_ips"], 2)
            self.assertEqual(daily[1]["clicks"], {"copy-home-prompt": 2})

            # Sparse data older than the calendar window is excluded by days=7.
            old_day = day2 - 80 * 86400
            storage.record_page_view(pv_db, ip_key, ip1, now=old_day)
            recent = storage.read_daily_telemetry(pv_db, clicks_db, days=7, now=day2)
            self.assertNotIn(storage.utc_day(old_day), [row["day"] for row in recent])

    def test_presence_counts_task_display_heartbeat_agents(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "verdicts.sqlite3"
            gaps = [{"id": "L-goldbach-p1", "statement": "∀ n : Nat, n = n", "module": "M.One", "file": "lean/One.lean", "imports": []}]
            secret = b"0" * 32
            desk = desk_mod.Desk(db, gaps, secret, slug="goldbach")
            now = int(time.time())
            auth = desk_mod.contributor_pass(secret, 701, "alice", now + 600)
            status, _ = desk.display_lease("register", {"gap": "L-goldbach-p1"}, auth, now)
            self.assertEqual(status, 200)
            presence = SitePresence([desk])
            snap = presence.snapshot()
            self.assertEqual(snap["reported_agents"], 1)
            self.assertEqual(snap["agents"], 1)

    def test_logging_util_request_id_and_events_jsonl(self):
        self.assertEqual(logging_util.classify_client("Mozilla/5.0 Chrome/130.0"), "browser")
        self.assertEqual(logging_util.classify_client("goldbach-cli/1.0"), "cli")
        self.assertEqual(logging_util.classify_client("goldbach-ops/1.0"), "ops_agent")
        self.assertEqual(logging_util.classify_client("Googlebot/2.1"), "bot")
        self.assertEqual(logging_util.classify_client(""), "other")

        with tempfile.TemporaryDirectory() as folder:
            log_dir = Path(folder) / "logs"
            tok = logging_util.set_request_id("req123456789")
            try:
                ok = logging_util.emit_event("moderation_logged", desk="goldbach", log_dir=log_dir, kind="tamper")
                self.assertTrue(ok)
            finally:
                logging_util.reset_request_id(tok)
            lines = (log_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            ev = json.loads(lines[0])
            self.assertEqual(ev["request_id"], "req123456789")
            self.assertEqual(ev["event"], "moderation_logged")
            self.assertEqual(ev["desk"], "goldbach")
            self.assertEqual(ev["kind"], "tamper")
