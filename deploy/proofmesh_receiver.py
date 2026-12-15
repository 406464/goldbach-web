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
import secrets
import time

SIGNATURE_WINDOW_SECONDS = 300
ADJUSTMENT_REASON_PREFIX = "proofmesh:distributions:"
SIGNING_KEYS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS proofmesh_signing_keys (
    github_uid INTEGER PRIMARY KEY,
    signing_secret TEXT NOT NULL,
    created_at INTEGER NOT NULL
)
"""


def ensure_signing_keys(conn) -> None:
    conn.execute(SIGNING_KEYS_TABLE_SQL)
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
    """Validate a distributions request body; raises ValueError on anything malformed."""
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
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
    return {
        "desk": body["desk"],
        "gap": body["gap"],
        "submission_id": body["submission_id"],
        "run_id": body["run_id"],
        "version": body["version"],
        "total": body["total"],
        "members": [
            {"uid": m["uid"], "login": m["login"], "weight": m["weight"]} for m in members
        ],
    }


def plan_awards(batch: dict) -> list[tuple[int, int]]:
    """Per-UID integer awards from the submitted weights, summing to total.

    Largest-remainder split keeps the result deterministic (ties broken by
    uid) and guarantees ``sum(awards) == total`` with non-negative integers.
    """
    total = batch["total"]
    members = batch["members"]
    if total <= 0 or not members:
        return []
    weight_sum = sum(member["weight"] for member in members)
    base = [(total * member["weight"]) // weight_sum for member in members]
    remainder = total - sum(base)
    order = sorted(
        range(len(members)),
        key=lambda index: (
            -((total * members[index]["weight"]) % weight_sum),
            members[index]["uid"],
        ),
    )
    for index in order[:remainder]:
        base[index] += 1
    return [(member["uid"], points) for member, points in zip(members, base)]


def batch_status(conn, batch: dict, now: int) -> str:
    """pending while a shared pool is unsettled; no_credit on a held account; posted otherwise."""
    from deploy import credit_points

    reason = credit_points.existing_credit_reason(conn, batch["run_id"], now)
    if reason is None:
        return "posted"
    if "awaiting settlement" in reason:
        return "pending"
    return "no_credit"


def apply_awards(conn, batch: dict, awards: list[tuple[int, int]], now: int, signer_uid: int, signer_login: str) -> list[tuple[int, int]]:
    """Record one point_adjustments row per awarded UID.

    ``point_adjustments.run_id`` is UNIQUE, so the owner row carries the batch
    run_id (audit link + replay anchor) while the remaining per-UID rows keep
    run_id NULL (SQLite UNIQUE admits repeated NULLs); idempotency keys on the
    batch reason plus UID, so a replay returns the recorded awards untouched.
    The shared-pool ``reward_shares`` branch lives in the desk database and is
    a v2 concern (concurrent solves); v1 cluster splits stay in this ledger.
    """
    reason = ADJUSTMENT_REASON_PREFIX + f"{batch['desk']}:{batch['submission_id']}"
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
    reason = ADJUSTMENT_REASON_PREFIX + f"{batch['desk']}:{batch['submission_id']}"
    rows = [
        dict(row)
        for row in conn.execute(
            "SELECT github_uid, points, handle, run_id, effective_at FROM point_adjustments WHERE reason = ? ORDER BY github_uid",
            (reason,),
        )
    ]
    return {
        "reason": reason,
        "status": "posted" if rows else "unknown",
        "awards": [{"uid": row["github_uid"], "points": row["points"]} for row in rows],
        "adjustments": rows,
    }

def main(argv=None) -> int:
    """Admin CLI: provision or rotate per-member signing keys."""
    import argparse

    parser = argparse.ArgumentParser(description="ProofMesh receiver admin utilities")
    parser.add_argument("--db", required=True, help="path to the admin sqlite database")
    sub = parser.add_subparsers(dest="command", required=True)
    key = sub.add_parser("provision-key", help="mint or rotate one member signing key")
    key.add_argument("--uid", type=int, required=True)
    args = parser.parse_args(argv)
    from deploy import credit_points

    conn = credit_points.open_verdicts(args.db)
    secret = provision_signing_key(conn, args.uid)
    print(secret)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
