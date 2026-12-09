import ipaddress
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web.handler_post import PostRoutesMixin

from deploy.desk import Desk
from deploy.presence import PublicWriteBudget, SitePresence, origin_allowed, write_hosts


class PresenceTests(unittest.TestCase):
    def test_visits_are_deduplicated_and_expire_after_the_last_visible_ping(self):
        counts = SitePresence([])
        with patch("deploy.presence.time.monotonic") as clock:
            clock.return_value = 100
            self.assertEqual(counts.snapshot()["visitors"], 0)
            self.assertEqual(counts.snapshot("first")["visitors"], 1)
            self.assertEqual(counts.snapshot("second")["visitors"], 2)
            clock.return_value = 140
            self.assertEqual(counts.snapshot("first")["visitors"], 2)
            clock.return_value = 190
            self.assertEqual(counts.snapshot()["visitors"], 1)
            clock.return_value = 230
            self.assertEqual(counts.snapshot()["visitors"], 0)

    def test_agent_seats_count_only_unfinished_unsubmitted_live_leases_across_desks(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        desks = [Desk(folder / f"{i}.sqlite3", [], b"test") for i in range(2)]
        counts = SitePresence(desks)
        for desk in desks:
            with desk.transaction(write=True) as conn:
                rows = [
                    ("working", None, None, None, 201),
                    ("expired", None, None, None, 200),
                    ("submitted", 150, None, None, 300),
                    ("released", None, 160, None, 300),
                    ("finished", None, None, 170, 300),
                ]
                conn.executemany("""
                    INSERT INTO goldbach_leases
                      (gap, statement_sha256, handle, ip_key, claimed_at, absolute_expires_at,
                       token_hash, submitted_at, released_at, finished_at, expires_at)
                    VALUES ('test', 'test', 'user', 'local', 100, 500, ?, ?, ?, ?, ?)
                """, rows)
        with patch("deploy.presence.time.time", return_value=200), patch("deploy.presence.time.monotonic", return_value=50):
            self.assertEqual(counts.snapshot()["agents"], 2)
        with patch("deploy.presence.time.time", return_value=210), patch("deploy.presence.time.monotonic", return_value=60):
            self.assertEqual(counts.snapshot()["agents"], 0)


class PublicWriteBudgetTests(unittest.TestCase):
    def test_one_network_is_bounded_per_window_and_recovers_after_the_window(self):
        budget = PublicWriteBudget(window=60, capacity=8)
        for _ in range(8):
            self.assertTrue(budget.allow("presence:203.0.113.7", 8, now=100))
        self.assertFalse(budget.allow("presence:203.0.113.7", 8, now=110))
        self.assertTrue(budget.allow("presence:198.51.100.4", 8, now=110))
        self.assertTrue(budget.allow("presence:203.0.113.7", 8, now=161))
        self.assertEqual(sorted(budget.used), ["presence:198.51.100.4", "presence:203.0.113.7"])

    def test_separate_buckets_do_not_share_a_quota(self):
        budget = PublicWriteBudget(window=60)
        for _ in range(4):
            self.assertTrue(budget.allow("track:203.0.113.7", 4, now=100))
        self.assertFalse(budget.allow("track:203.0.113.7", 4, now=100))
        self.assertTrue(budget.allow("presence:203.0.113.7", 4, now=100))

    def test_site_hosts_accept_apex_and_subdomains_and_reject_lookalikes(self):
        hosts = write_hosts("https://www.goldbach.tech/")
        self.assertEqual(hosts, {"www.goldbach.tech", "goldbach.tech"})
        for allowed in ("https://www.goldbach.tech", "https://goldbach.tech",
                        "https://proofmesh.goldbach.tech"):
            self.assertTrue(origin_allowed(allowed, hosts), allowed)
        for rejected in ("https://goldbach.tech.evil.example", "https://evil.example",
                         "https://wwwgoldbach.tech"):
            self.assertFalse(origin_allowed(rejected, hosts), rejected)
        self.assertTrue(origin_allowed(None, hosts))
        self.assertTrue(origin_allowed("", hosts))

    def test_known_visitor_can_be_recognised_without_renewing_it(self):
        counts = SitePresence([])
        with patch("deploy.presence.time.monotonic") as clock:
            clock.return_value = 100
            self.assertFalse(counts.knows_visitor("a" * 32))
            counts.visitor_count("a" * 32)
            self.assertTrue(counts.knows_visitor("a" * 32))
            clock.return_value = 200
            self.assertFalse(counts.knows_visitor("a" * 32))


class PublicWriteGateTests(unittest.TestCase):
    """The handler-side gate: same-site origin check plus the per-network quota."""

    class Handler(PostRoutesMixin):
        APP = SimpleNamespace(
            SITE_WRITE_HOSTS=write_hosts("https://www.goldbach.tech/"),
            PRESENCE_VISITOR_LIMIT=8,
            TRACK_WRITE_LIMIT=20,
            PUBLIC_WRITE_BUDGET=PublicWriteBudget(window=60),
        )

        def __init__(self, origin=None, ip="203.0.113.7"):
            self.headers = {} if origin is None else {"Origin": origin}
            self._ip = ip

        def client_ip(self):
            return ipaddress.ip_address(self._ip)

        def reply(self, status, body, **kwargs):
            return status, json.loads(body), kwargs

    def setUp(self):
        self.app = self.Handler.APP
        self.app.PUBLIC_WRITE_BUDGET = PublicWriteBudget(window=60)

    def test_foreign_origin_is_refused_before_any_accounting(self):
        gate = self.Handler("https://evil.example").public_write_gate("track", 20)
        self.assertEqual(gate[0], 403)
        self.assertEqual(dict(self.app.PUBLIC_WRITE_BUDGET.used), {})

    def test_same_site_and_missing_origin_pass_the_origin_check(self):
        for origin in (None, "https://www.goldbach.tech", "https://goldbach.tech",
                       "https://proofmesh.goldbach.tech"):
            self.assertIsNone(self.Handler(origin).public_write_gate("track", 20), origin)

    def test_one_network_hits_its_ceiling_and_the_next_network_does_not(self):
        handler = self.Handler()
        for _ in range(20):
            self.assertIsNone(handler.public_write_gate("track", 20))
        limited = handler.public_write_gate("track", 20)
        self.assertEqual(limited[0], 429)
        self.assertEqual(limited[2]["retry_after"], 60)
        self.assertIsNone(self.Handler(ip="203.0.113.8").public_write_gate("track", 20))

    def test_ipv6_sources_share_a_quota_only_inside_one_sixty_four(self):
        handler = self.Handler(ip="2001:db8:1234:5678::1")
        for _ in range(8):
            self.assertIsNone(handler.public_write_gate("presence", 8))
        self.assertEqual(handler.public_write_gate("presence", 8)[0], 429)
        self.assertEqual(self.Handler(ip="2001:db8:1234:5678::ffff").public_write_gate("presence", 8)[0], 429)
        self.assertIsNone(self.Handler(ip="2001:db8:1234:5679::1").public_write_gate("presence", 8))

    def test_free_heartbeats_keep_the_origin_check_but_skip_the_quota(self):
        handler = self.Handler("https://www.goldbach.tech")
        for _ in range(40):
            self.assertIsNone(handler.public_write_gate("presence", 8, charge=False))
        self.assertEqual(dict(self.app.PUBLIC_WRITE_BUDGET.used), {})
        cross = self.Handler("https://evil.example").public_write_gate("presence", 8, charge=False)
        self.assertEqual(cross[0], 403)
