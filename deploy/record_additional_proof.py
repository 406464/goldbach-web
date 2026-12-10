#!/usr/bin/env python3
"""Record, inspect, or revoke auditable re-verified additional proofs."""

import argparse
import json
import re
import sqlite3
import time

if __package__:
    from . import admin_db
    from .desk import canonical_handle
else:
    import admin_db
    from desk import canonical_handle

HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ARCHIVE_PATH = re.compile(r"^lean/Archive/[A-Za-z0-9_./-]+\.lean$")


def open_verdicts(db_path):
    conn = sqlite3.connect(admin_db.legacy_path(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS additional_proofs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            gap TEXT NOT NULL,
            handle TEXT NOT NULL,
            github_uid INTEGER,
            original_run_id INTEGER UNIQUE,
            original_submitted_at INTEGER NOT NULL,
            reverified_at INTEGER NOT NULL,
            source_sha256 TEXT NOT NULL,
            commit_sha TEXT NOT NULL,
            file_path TEXT NOT NULL,
            reason TEXT NOT NULL,
            counts_as_proof INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS additional_proofs_gap
            ON additional_proofs(gap, original_submitted_at, id);
        CREATE INDEX IF NOT EXISTS additional_proofs_handle
            ON additional_proofs(handle);
    """)
    return conn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    admin_db.options(parser)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="list all recorded additional proofs")
    group.add_argument("--record", action="store_true", help="record an auditable re-verified additional proof")
    group.add_argument("--revoke", action="store_true", help="delete a record by --id or --run-id")
    parser.add_argument("--gap", help="associated lemma ID")
    parser.add_argument("--handle", help="GitHub login handle")
    parser.add_argument("--uid", type=int, help="GitHub numeric user ID")
    parser.add_argument("--run-id", type=int, help="original desk run ID (enforces idempotency and lease verification)")
    parser.add_argument("--original-submitted-at", type=int, help="original submission unix timestamp")
    parser.add_argument("--reverified-at", type=int, help="clean-room re-verification unix timestamp")
    parser.add_argument("--source-sha256", help="SHA-256 hex digest of the verified Lean source")
    parser.add_argument("--commit-sha", help="40-hex Git commit SHA on main containing the archived proof")
    parser.add_argument("--file-path", help="repository path under lean/Archive/.../*.lean")
    parser.add_argument("--reason", help="audit reason code (e.g. kproof_redeclares_false_positive)")
    parser.add_argument("--no-count", action="store_true", help="archive without incrementing contributor proof count")
    parser.add_argument("--id", type=int, help="record row ID (for --revoke)")
    args = parser.parse_args()

    now = int(time.time())
    with admin_db.connection(args, parser, open_verdicts) as conn:
        if args.list:
            rows = [dict(r) for r in conn.execute("SELECT * FROM additional_proofs ORDER BY id DESC")]
            print(json.dumps({"additional_proofs": rows}, ensure_ascii=False, indent=2))
            return

        if args.revoke:
            if args.id is None and args.run_id is None:
                parser.error("--revoke requires --id or --run-id")
            with admin_db.mutation(conn):
                if args.id is not None:
                    removed = conn.execute("DELETE FROM additional_proofs WHERE id = ?", (args.id,)).rowcount
                else:
                    removed = conn.execute(
                        "DELETE FROM additional_proofs WHERE original_run_id = ?", (args.run_id,)
                    ).rowcount
            print(json.dumps({"revoked": removed > 0, "removed": removed}))
            return

        handle = canonical_handle(args.handle) if args.handle else None
        if args.handle and not handle:
            parser.error("invalid GitHub handle")
        uid = args.uid
        gap = args.gap
        submitted_at = args.original_submitted_at
        source_sha256 = args.source_sha256.lower() if args.source_sha256 else None

        if args.run_id is not None:
            lease = conn.execute(
                """SELECT handle, github_uid, gap, submitted_at, finished_at, source_sha256
                   FROM goldbach_leases WHERE run_id = ?""",
                (args.run_id,),
            ).fetchone()
            if lease is None:
                parser.error(f"run_id {args.run_id} not found in goldbach_leases")
            if handle is None:
                handle = lease["handle"]
            elif handle != lease["handle"]:
                parser.error(f"--handle {handle} does not match lease handle {lease['handle']}")
            if uid is None and lease["github_uid"] is not None:
                uid = int(lease["github_uid"])
            elif args.environment and lease["github_uid"] is not None and uid != lease["github_uid"]:
                parser.error("--uid 与所选研究桌的原记录不一致")
            if gap is None:
                gap = lease["gap"]
            elif gap != lease["gap"]:
                parser.error(f"--gap {gap} does not match lease gap {lease['gap']}")
            if submitted_at is None:
                submitted_at = lease["submitted_at"] or lease["finished_at"]
            lease_sha = (lease["source_sha256"] or "").lower()
            if source_sha256 is None and lease_sha:
                source_sha256 = lease_sha
            elif lease_sha and source_sha256 != lease_sha:
                parser.error(f"--source-sha256 {source_sha256} does not match lease source_sha256 {lease_sha}")

        if not gap:
            parser.error("--record requires --gap (or a matching --run-id)")
        if not handle:
            parser.error("--record requires --handle (or a matching --run-id)")
        if submitted_at is None or submitted_at <= 0:
            parser.error("--record requires --original-submitted-at (or a matching --run-id)")
        if not source_sha256 or not HEX64.fullmatch(source_sha256):
            parser.error("--record requires a 64-hex --source-sha256")
        commit_sha = (args.commit_sha or "").lower()
        if not HEX40.fullmatch(commit_sha):
            parser.error("--record requires a 40-hex --commit-sha")
        file_path = args.file_path or ""
        if not ARCHIVE_PATH.fullmatch(file_path) or ".." in file_path:
            parser.error("--record requires --file-path under lean/Archive/.../*.lean")
        if not args.reason or not args.reason.strip():
            parser.error("--record requires a non-empty --reason")
        reverified_at = args.reverified_at if args.reverified_at is not None else now
        counts_as_proof = 0 if args.no_count else 1

        try:
            with admin_db.mutation(conn):
                cur = conn.execute(
                    """
                    INSERT INTO additional_proofs (
                        gap, handle, github_uid, original_run_id, original_submitted_at,
                        reverified_at, source_sha256, commit_sha, file_path, reason,
                        counts_as_proof, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        gap, handle, uid, args.run_id, submitted_at, reverified_at,
                        source_sha256, commit_sha, file_path, args.reason.strip(),
                        counts_as_proof, now,
                    ),
                )
            print(json.dumps({
                "recorded": True,
                "id": admin_db.assigned_id(conn, cur, "additional_proofs"),
                "gap": gap,
                "handle": handle,
                "github_uid": uid,
                "original_run_id": args.run_id,
                "original_submitted_at": submitted_at,
                "reverified_at": reverified_at,
                "source_sha256": source_sha256,
                "commit_sha": commit_sha,
                "file_path": file_path,
                "reason": args.reason.strip(),
                "counts_as_proof": bool(counts_as_proof),
                "created_at": now,
            }, ensure_ascii=False))
        except sqlite3.IntegrityError:
            existing = conn.execute(
                "SELECT * FROM additional_proofs WHERE original_run_id = ?", (args.run_id,)
            ).fetchone()
            if existing is None:
                raise
            existing = dict(existing)
            print(json.dumps({"recorded": False, "duplicate": True, "existing": existing}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise SystemExit(str(exc)) from exc
