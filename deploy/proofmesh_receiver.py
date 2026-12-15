"""ProofMesh score-report receiver (ProofMesh-org/ProofMesh#507).

Server side of the internal report channel described by the historical #540
contract (`docs/INTERFACE_CONTRACT.md` §「Goldbach 贡献分与到账记录」 in the
ProofMesh repo, commit cd5326b): verify the `X-PM-Time` / `X-PM-Signature`
HMAC-SHA256 scheme (raw hex over `METHOD\\npath\\ntime\\nraw body`), plan a
distributions batch into per-UID integer awards (amounts are authoritative
here: computed from the submitted weights, never taken from the client),
record them in the auditable `point_adjustments` ledger with run_id
idempotency, and answer `pending` while a shared reward pool is unsettled.
Heartbeat batches are out of v1 scope.

Design notes (tmp/507-s3b-spec.md):
- per-member signing keys live in `proofmesh_signing_keys` (provisioned by an
  admin flow out-of-band); the signer is identified by the `X-PM-Uid` header
  (v1 addition; the #540 body contract is untouched).
- awards use a deterministic largest-remainder split so they always sum to
  the batch total and stay non-negative integers.
"""

import hashlib
import hmac
import json
import secrets
import time

SIGNATURE_WINDOW_SECONDS = 300
ADJUSTMENT_REASON_PREFIX = "proofmesh:distributions:"
# Award amounts are authoritative *here* and denominated in **whole points**
# (the unit point_adjustments and the desk ranking sum). The sender's `total`
# is a weight denominator, never a payout: reading it as points would credit
# every batch by the weight scale (1e6) — see the X1 review finding.
AWARD_UNITS = "points"
SIGNING_KEYS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS proofmesh_signing_keys (
    github_uid INTEGER PRIMARY KEY,
    signing_secret TEXT NOT NULL,
    created_at INTEGER NOT NULL
)
"""
# One row per (desk, submission_id): the atomic first-writer claim that makes
# a batch's verdict and per-UID awards immutable, and the body digest that
# turns a same-key replay with a *changed* payload into a loud 409 instead of
# a silent return of the prior set (review X3).
BATCHES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS proofmesh_distribution_batches (
    desk TEXT NOT NULL,
    submission_id TEXT NOT NULL,
    run_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    gap TEXT NOT NULL,
    body_digest TEXT NOT NULL,
    weight_total INTEGER NOT NULL,
    total_units INTEGER NOT NULL,
    reserved_units INTEGER NOT NULL,
    status TEXT NOT NULL,
    signer_uid INTEGER,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (desk, submission_id)
)
"""
BATCH_AWARD_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS proofmesh_distribution_awards (
    desk TEXT NOT NULL,
    submission_id TEXT NOT NULL,
    github_uid INTEGER NOT NULL,
    handle TEXT NOT NULL,
    points INTEGER NOT NULL,
    weight INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (desk, submission_id, github_uid)
)
"""


def ensure_signing_keys(conn) -> None:
    conn.execute(SIGNING_KEYS_TABLE_SQL)
    conn.execute(BATCHES_TABLE_SQL)
    conn.execute(BATCH_AWARD_TABLE_SQL)
    conn.commit()


def provision_signing_key(conn, uid: int, now: int | None = None, secret: str | None = None) -> str:
    """Mint (or rotate) the per-member signing secret; the caller prints it once."""
    ensure_signing_keys(conn)
    now = int(time.time()) if now is None else now
    secret = secrets.token_urlsafe(32) if secret is None else secret
    conn.execute(
        """
        INSERT INTO proofmesh_signing_keys (github_uid, signing_secret, created_at)
        VALUES (?, ?, ?)
        ON CONFLICT(github_uid) DO UPDATE SET signing_secret = excluded.signing_secret
        """,
        (uid, secret, now),
    )
    conn.commit()
    return secret


def lookup_signing_secret(conn, uid: int) -> bytes | None:
    row = conn.execute(
        "SELECT signing_secret FROM proofmesh_signing_keys WHERE github_uid = ?", (uid,)
    ).fetchone()
    return row[0].encode("utf-8") if row is not None else None


def signature_message(method: str, path: str, unix_time: str, raw_body: bytes) -> bytes:
    return f"{method}\n{path}\n{unix_time}\n{raw_body.decode('utf-8')}".encode("utf-8")


def verify_signature(
    secret: bytes,
    method: str,
    path: str,
    unix_time: str,
    raw_body: bytes,
    supplied: str,
    now: int | None = None,
    window: int = SIGNATURE_WINDOW_SECONDS,
) -> bool:
    """Constant-time check of X-PM-Signature plus the replay window on X-PM-Time."""
    if now is None:
        now = int(time.time())
    try:
        timestamp = int(unix_time)
    except (TypeError, ValueError):
        return False
    if abs(now - timestamp) > window:
        return False
    expected = hmac.new(secret, signature_message(method, path, unix_time, raw_body), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, supplied or "")


def parse_batch(body) -> dict:
    """Validate a distributions request body; raises ValueError on anything malformed.

    `total` is the sender's full **weight denominator** (including unbound
    members' reserved shares), never a payout: awards are computed here in
    whole points from the authoritative per-run pool (X1). The reported member
    weights must sum to at most `total`; a smaller total is rejected, and the
    difference (unbound shares) stays reserved, not distributed.
    """
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    version = body.get("contract_version", 1)
    if version != 1 or isinstance(version, bool):
        raise ValueError("unsupported contract_version")
    for field in ("desk", "gap", "submission_id"):
        value = body.get(field)
        if not isinstance(value, str) or not value:
            raise ValueError(f"field {field} must be a non-empty string")
    for field in ("run_id", "version", "total"):
        value = body.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"field {field} must be a non-negative integer")
    members = body.get("members")
    if not isinstance(members, list) or not members:
        raise ValueError("members must be a non-empty list")
    seen = set()
    for member in members:
        if not isinstance(member, dict):
            raise ValueError("member must be an object")
        uid = member.get("uid")
        login = member.get("login")
        weight = member.get("weight")
        if not isinstance(uid, int) or isinstance(uid, bool) or uid <= 0:
            raise ValueError("member uid must be a positive integer")
        if not isinstance(login, str) or not login:
            raise ValueError("member login must be a non-empty string")
        if not isinstance(weight, int) or isinstance(weight, bool) or weight <= 0:
            raise ValueError("member weight must be a positive integer")
        if uid in seen:
            raise ValueError(f"duplicate member uid {uid}")
        seen.add(uid)
    weight_total = sum(member["weight"] for member in members)
    if body["total"] <= 0 or weight_total > body["total"]:
        raise ValueError("field total must be at least the sum of member weights")
    return {
        "desk": body["desk"],
        "gap": body["gap"],
        "submission_id": body["submission_id"],
        "run_id": body["run_id"],
        "version": body["version"],
        "total": body["total"],
        "weight_total": weight_total,
        "members": [
            {"uid": m["uid"], "login": m["login"], "weight": m["weight"]} for m in members
        ],
    }


def body_digest(raw: bytes) -> str:
    """Immutable request fingerprint stored with the batch claim (X3)."""
    return hashlib.sha256(raw).hexdigest()


def batch_key(batch: dict) -> str:
    return f"{batch['desk']}:{batch['submission_id']}"


def adjustment_reason(batch: dict) -> str:
    return ADJUSTMENT_REASON_PREFIX + batch_key(batch)


def reversal_reason(batch: dict) -> str:
    return adjustment_reason(batch) + ":reversal"


def reverse_batch(conn, desk: str, submission_id: str, now: int | None = None) -> dict:
    """Append negative point_adjustments rows reversing one posted batch.

    Original ledger rows are never edited or deleted: one negative row per
    awarded UID is appended under a distinct `:reversal` reason and the batch
    row flips to `reversed`. Repeating the reversal is a no-op returning the
    existing negative rows.
    """
    ensure_signing_keys(conn)
    batch = {"desk": desk, "submission_id": submission_id}
    stored = _load_batch(conn, batch)
    if stored is None:
        raise KeyError(batch_key(batch))
    reason = reversal_reason(batch)
    existing = [
        dict(row)
        for row in conn.execute(
            "SELECT github_uid, handle, points FROM point_adjustments WHERE reason = ? ORDER BY github_uid",
            (reason,),
        )
    ]
    if existing:
        return {
            "status": "reversed",
            "reason": reason,
            "reversal": [
                {"uid": row["github_uid"], "handle": row["handle"], "points": row["points"]}
                for row in existing
            ],
        }
    if stored["status"] != "posted":
        raise ValueError(f"batch {batch_key(batch)} is not posted (status {stored['status']})")
    awards = [
        dict(row)
        for row in conn.execute(
            "SELECT github_uid, handle, points FROM proofmesh_distribution_awards"
            " WHERE desk = ? AND submission_id = ? ORDER BY github_uid",
            (desk, submission_id),
        )
    ]
    if not awards:
        raise ValueError("posted batch has no awards to reverse")
    now = int(time.time()) if now is None else now
    for row in awards:
        conn.execute(
            """
            INSERT INTO point_adjustments (
                handle, github_uid, points, reason, gap, run_id, effective_at, created_at
            ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                row["handle"],
                row["github_uid"],
                -int(row["points"]),
                reason,
                stored["gap"],
                now,
                now,
            ),
        )
    conn.execute(
        "UPDATE proofmesh_distribution_batches SET status = 'reversed'"
        " WHERE desk = ? AND submission_id = ?",
        (desk, submission_id),
    )
    conn.commit()
    return {
        "status": "reversed",
        "reason": reason,
        "reversal": [
            {"uid": row["github_uid"], "handle": row["handle"], "points": -int(row["points"])}
            for row in awards
        ],
    }


def _load_batch(conn, batch: dict):
    return conn.execute(
        "SELECT * FROM proofmesh_distribution_batches WHERE desk = ? AND submission_id = ?",
        (batch["desk"], batch["submission_id"]),
    ).fetchone()


def _load_awards(conn, batch: dict):
    return [
        dict(row)
        for row in conn.execute(
            "SELECT github_uid, handle, points, weight FROM proofmesh_distribution_awards"
            " WHERE desk = ? AND submission_id = ? ORDER BY github_uid",
            (batch["desk"], batch["submission_id"]),
        )
    ]


def run_verdict(conn, batch: dict) -> str:
    """Authoritative acceptance evidence for the reported run (X2).

    A valid signature only proves *who* sent the batch; entitlement comes from
    the desk's own lease record. Anything other than an ACCEPTED, non-cut lease
    for the reported run_id is refused: no lease row, a cut, a pending/rejected
    verdict or a missing run all fail closed.
    """
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "goldbach_leases" not in tables:
        return "no_lease_evidence"
    lease = conn.execute(
        "SELECT kind, verdict FROM goldbach_leases WHERE run_id = ?", (batch["run_id"],)
    ).fetchone()
    if lease is None:
        return "no_lease_evidence"
    if lease["kind"] == "cut":
        return "cut_kind"
    if lease["verdict"] != "ACCEPTED":
        return "not_accepted"
    return "accepted"


def plan_awards(batch: dict, pool_units: int) -> list[tuple[int, int]]:
    """Per-UID integer awards in whole points, summing to the authoritative pool.

    Largest-remainder split keeps the result deterministic (ties broken by uid)
    and guarantees ``sum(awards) == pool_units`` with non-negative integers.
    The pool is the desk's per-run award (`point_adjustments.points` on the
    run's lease row), never the sender's weight denominator.
    """
    members = batch["members"]
    if pool_units <= 0 or not members:
        return []
    weight_total = batch["weight_total"]
    denominator = batch["total"]
    if denominator <= 0 or weight_total > denominator:
        raise ValueError("invalid weight denominator")
    # Unbound shares (denominator - member weights) stay reserved: only the
    # eligible fraction of the pool is split across the reported members.
    eligible_pool = (pool_units * weight_total) // denominator
    base = [(eligible_pool * member["weight"]) // weight_total for member in members]
    remainder = eligible_pool - sum(base)
    order = sorted(
        range(len(members)),
        key=lambda index: (
            -((eligible_pool * members[index]["weight"]) % weight_total),
            members[index]["uid"],
        ),
    )
    for index in order[:remainder]:
        base[index] += 1
    return [(member["uid"], points) for member, points in zip(members, base)]


def authoritative_pool(conn, batch: dict) -> int | None:
    """The desk's own award for this run, in whole points.

    Prefer the lease row's recorded points; fall back to the ledger's
    first-solution adjustment for the run. ``None`` means the desk has no
    authoritative amount for this run yet, and the batch stays pending.
    """
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "goldbach_leases" in tables:
        lease = conn.execute(
            "SELECT points FROM goldbach_leases WHERE run_id = ?", (batch["run_id"],)
        ).fetchone()
        if lease is not None and lease["points"] is not None and int(lease["points"]) > 0:
            return int(lease["points"])
    row = conn.execute(
        "SELECT SUM(points) AS points FROM point_adjustments WHERE run_id = ?",
        (batch["run_id"],),
    ).fetchone()
    if row is not None and row["points"] is not None and int(row["points"]) > 0:
        return int(row["points"])
    return None


def batch_status(conn, batch: dict, now: int) -> str:
    """posted only on authoritative evidence; pending while unsettled; no_credit on a hold.

    Order matters (X2): the acceptance evidence is checked first, so a signed
    batch for an unaccepted run is refused rather than parked as pending. Only
    once the run is accepted does the shared-pool settlement state decide
    between pending (unsettled) and a posted credit.
    """
    from deploy import credit_points

    if run_verdict(conn, batch) != "accepted":
        return "no_credit"
    reason = credit_points.existing_credit_reason(conn, batch["run_id"], now)
    if reason is not None:
        return "pending" if "awaiting settlement" in reason else "no_credit"
    if authoritative_pool(conn, batch) is None:
        return "pending"
    return "posted"


def claim_batch(conn, batch: dict, raw: bytes, now: int, signer_uid: int) -> tuple[str, list]:
    """Atomically claim the batch and record its verdict, awards and digest.

    First writer wins on `(desk, submission_id)`: a concurrent same-batch
    delivery cannot double-commit credits (X3). An identical replay returns
    the recorded awards untouched; a same-key request with a *different* body
    raises `BatchConflict` instead of quietly reusing the prior decision.
    """
    ensure_signing_keys(conn)
    digest = body_digest(raw)
    existing = _load_batch(conn, batch)
    if existing is not None:
        if existing["body_digest"] != digest:
            raise BatchConflict(batch_key(batch))
        awards = [
            (row["github_uid"], row["points"])
            for row in _load_awards(conn, batch)
        ]
        return existing["status"], awards
    status = batch_status(conn, batch, now)
    pool = authoritative_pool(conn, batch) if status == "posted" else 0
    awards = plan_awards(batch, pool) if status == "posted" else []
    conn.execute(
        """
        INSERT INTO proofmesh_distribution_batches (
            desk, submission_id, run_id, version, gap, body_digest, weight_total,
            total_units, reserved_units, status, signer_uid, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            batch["desk"],
            batch["submission_id"],
            batch["run_id"],
            batch["version"],
            batch["gap"],
            digest,
            batch["weight_total"],
            pool,
            0,
            status,
            signer_uid,
            now,
        ),
    )
    if status == "posted":
        for uid, points in awards:
            handle = next(
                (m["login"] for m in batch["members"] if m["uid"] == uid), f"uid:{uid}"
            )
            weight = next(m["weight"] for m in batch["members"] if m["uid"] == uid)
            conn.execute(
                """
                INSERT INTO proofmesh_distribution_awards (
                    desk, submission_id, github_uid, handle, points, weight, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (batch["desk"], batch["submission_id"], uid, handle, points, weight, now),
            )
        # The auditable ledger row: owner row carries the batch run_id (audit
        # link + replay anchor), per-UID rows keep run_id NULL so the UNIQUE
        # index does not collide across the cluster split.
        reason = adjustment_reason(batch)
        for uid, points in awards:
            handle = next(
                (m["login"] for m in batch["members"] if m["uid"] == uid), f"uid:{uid}"
            )
            conn.execute(
                """
                INSERT INTO point_adjustments (
                    handle, github_uid, points, reason, gap, run_id, effective_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    handle,
                    uid,
                    points,
                    reason,
                    batch["gap"],
                    batch["run_id"] if uid == signer_uid else None,
                    now,
                    now,
                ),
            )
    conn.commit()
    return status, awards


class BatchConflict(ValueError):
    """A same-key request carried a different body than the claimed batch."""


def apply_awards(conn, batch: dict, awards: list[tuple[int, int]], now: int, signer_uid: int, signer_login: str) -> list[tuple[int, int]]:
    """Record one point_adjustments row per awarded UID.

    ``point_adjustments.run_id`` is UNIQUE, so the owner row carries the batch
    run_id (audit link + replay anchor) while the remaining per-UID rows keep
    run_id NULL (SQLite UNIQUE admits repeated NULLs); idempotency keys on the
    batch reason plus UID, so a replay returns the recorded awards untouched.
    The shared-pool ``reward_shares`` branch lives in the desk database and is
    a v2 concern (concurrent solves); v1 cluster splits stay in this ledger.
    """
    reason = adjustment_reason(batch)
    existing = conn.execute(
        "SELECT github_uid, points FROM point_adjustments WHERE reason = ? ORDER BY github_uid",
        (reason,),
    ).fetchall()
    if existing:
        return [(row[0], row[1]) for row in existing]
    login_by_uid = {member["uid"]: member["login"] for member in batch["members"]}
    for index, (uid, points) in enumerate(awards):
        conn.execute(
            """
            INSERT INTO point_adjustments (
                handle, github_uid, points, reason, gap, run_id, effective_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                login_by_uid.get(uid, f"uid:{uid}"),
                uid,
                points,
                reason,
                batch["gap"],
                batch["run_id"] if uid == signer_uid else None,
                now,
                now,
            ),
        )
    conn.commit()
    return list(awards)


def credit_status(conn, batch: dict) -> dict:
    """Read-back for the polling revocation channel (push/callback stays optional)."""
    ensure_signing_keys(conn)
    reason = adjustment_reason(batch)
    rows = [
        dict(row)
        for row in conn.execute(
            "SELECT github_uid, points, handle, run_id, effective_at FROM point_adjustments WHERE reason = ? ORDER BY github_uid",
            (reason,),
        )
    ]
    reversal_rows = [
        dict(row)
        for row in conn.execute(
            "SELECT github_uid, points, handle, run_id, effective_at FROM point_adjustments WHERE reason = ? ORDER BY github_uid",
            (reversal_reason(batch),),
        )
    ]
    stored = _load_batch(conn, batch)
    if stored is not None and stored["status"] == "reversed":
        status = "reversed"
    elif rows:
        status = "posted"
    else:
        status = "unknown"
    payload = {
        "reason": reason,
        "status": status,
        "awards": [{"uid": row["github_uid"], "points": row["points"]} for row in rows],
        "adjustments": rows,
    }
    if reversal_rows:
        payload["reversal"] = [
            {"uid": row["github_uid"], "points": row["points"]} for row in reversal_rows
        ]
    return payload

def main(argv=None) -> int:
    """Admin CLI: provision/rotate signing keys, or reverse a posted batch."""
    import argparse

    from deploy import admin_db

    parser = argparse.ArgumentParser(description="ProofMesh receiver admin utilities")
    admin_db.options(parser, desk=False)
    parser.add_argument("--db", type=Path, help="仅用于未绑定的旧版研究桌数据库")
    sub = parser.add_subparsers(dest="command", required=True)
    key = sub.add_parser("provision-key", help="mint or rotate one member signing key")
    key.add_argument("--uid", type=int, required=True)
    reverse = sub.add_parser(
        "reverse", help="append negative ledger rows reversing one posted batch"
    )
    reverse.add_argument("--desk", required=True)
    reverse.add_argument("--submission-id", required=True)
    args = parser.parse_args(argv)
    from deploy import credit_points

    def run(conn) -> None:
        if args.command == "provision-key":
            print(provision_signing_key(conn, args.uid))
        else:
            print(
                json.dumps(
                    reverse_batch(conn, args.desk, args.submission_id),
                    ensure_ascii=False,
                )
            )

    if args.environment:
        # Three-DB mode goes through the scoped lifecycle, never a raw path.
        with admin_db.connection(args, parser, credit_points.open_verdicts, desk=False) as conn:
            run(conn)
    else:
        conn = credit_points.open_verdicts(args.db)
        try:
            run(conn)
        finally:
            conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
