"""Short-lived, site-wide counts for the public presence widget (legacy leases + task-display heartbeats)."""

from contextlib import closing
import sqlite3
if __package__:
    from .web.three_db_guard import connect_service
else:
    from web.three_db_guard import connect_service
import time
from collections import OrderedDict
from threading import Lock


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

    def knows_visitor(self, visitor):
        """Return whether `visitor` is already active in the current window without mutating state."""
        if visitor is None:
            return False
        with self.lock:
            now = time.monotonic()
            while self.visitors and next(iter(self.visitors.values())) <= now - self.window:
                self.visitors.popitem(last=False)
            return visitor in self.visitors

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
                                with closing(connect_service(display_db, timeout=5)) as dconn:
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
