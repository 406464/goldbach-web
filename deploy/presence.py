"""Short-lived, site-wide counts for the public presence widget (legacy leases + task-display heartbeats)."""

from contextlib import closing
import sqlite3
import time
from collections import OrderedDict
from threading import Lock
from urllib.parse import urlsplit


class SitePresence:
    window = 90
    capacity = 32768

    def __init__(self, desks):
        self.desks = tuple(desks)
        self.visitors = OrderedDict()
        self.lock = Lock()
        self.agent_lock = Lock()
        self.agent_count = None
        self.reported_count = None
        self.refresh_at = 0

    def visitor_count(self, visitor=None):
        with self.lock:
            now = time.monotonic()
            while self.visitors and next(iter(self.visitors.values())) <= now - self.window:
                self.visitors.popitem(last=False)
            if visitor is not None:
                self.visitors[visitor] = now
                self.visitors.move_to_end(visitor)
                if len(self.visitors) > self.capacity:
                    self.visitors.popitem(last=False)
            return len(self.visitors)

    def knows_visitor(self, visitor):
        """Whether this identifier is still inside the visible window (a repeat heartbeat)."""
        with self.lock:
            stamp = self.visitors.get(visitor)
            return stamp is not None and stamp > time.monotonic() - self.window

    def snapshot(self, visitor=None):
        visitors = self.visitor_count(visitor)

        # One small read per desk (plus shared task-display DB) per ten seconds, shared by all visitors.
        with self.agent_lock:
            if time.monotonic() >= self.refresh_at:
                wall_time = int(time.time())
                legacy_count = 0
                reported_count = 0
                seen_display_dbs = set()
                try:
                    for desk in self.desks:
                        with desk.transaction() as conn:
                            legacy_count += conn.execute("""
                                SELECT COUNT(*) FROM goldbach_leases
                                WHERE submitted_at IS NULL AND released_at IS NULL
                                  AND finished_at IS NULL AND expires_at > ?
                            """, (wall_time,)).fetchone()[0]
                        display_db = getattr(desk, "display_db", None)
                        if display_db is not None:
                            key = str(display_db)
                            if key not in seen_display_dbs:
                                seen_display_dbs.add(key)
                                with closing(sqlite3.connect(display_db, timeout=5)) as dconn:
                                    reported_count += dconn.execute(
                                        "SELECT COUNT(*) FROM task_display_leases WHERE expires_at > ?",
                                        (wall_time,),
                                    ).fetchone()[0]
                    self.reported_count = reported_count
                    self.agent_count = legacy_count + reported_count
                except sqlite3.Error:
                    self.agent_count = None
                    self.reported_count = None
                self.refresh_at = time.monotonic() + 10
            return {
                "visitors": visitors,
                "agents": self.agent_count,
                "reported_agents": self.reported_count,
                "window_seconds": self.window,
            }


class PublicWriteBudget:
    """Windowed per-network quota for the two unauthenticated counter writes.

    Both write faces key their state on caller-supplied values — a client-chosen 32-hex visitor
    identifier and a whitelisted link key — so without a bound on what one network may contribute,
    any host can grow the visitor window and the click table without limit. This counts
    contributions per ``bucket:network`` inside one window; the read side and the meaning of the
    counters stay untouched.
    """

    def __init__(self, window=60, capacity=8192):
        self.window = window
        self.capacity = capacity
        self.used = OrderedDict()
        self.lock = Lock()

    def allow(self, key, limit, now=None):
        """Record one contribution and report whether it fit. Repeat calls cost nothing once the
        limit is reached, so an over-quota caller cannot push the accounting further."""
        with self.lock:
            now = time.monotonic() if now is None else now
            cutoff = now - self.window
            while self.used and next(iter(self.used.values()))[0] <= cutoff:
                self.used.popitem(last=False)
            entry = self.used.get(key)
            if entry is None:
                if len(self.used) >= self.capacity:
                    self.used.popitem(last=False)
                self.used[key] = [now, 1]
                return True
            if entry[1] >= limit:
                return False
            entry[1] += 1
            self.used.move_to_end(key)
            return True


def write_hosts(public_site):
    """Hosts a browser may write the public counters from: the configured site origin, plus its
    apex when the site is served under ``www.`` (subdomains of those are accepted as well)."""
    host = (urlsplit(public_site).hostname or "").lower()
    hosts = {host} if host else set()
    if host.startswith("www."):
        hosts.add(host[len("www."):])
    return hosts


def origin_allowed(origin, hosts):
    """Same-site check for browser traffic. A request that carries no Origin at all is not
    rejected here — curl, monitors and the CLI never send one — it is still bound by the budget."""
    if not origin:
        return True
    host = (urlsplit(origin).hostname or "").lower()
    if not host:
        return False
    return any(host == allowed or host.endswith("." + allowed) for allowed in hosts)
