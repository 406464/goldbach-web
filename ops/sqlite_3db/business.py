"""Check desk-scoped reward and recovery semantics without rewriting historical rows."""
from collections import Counter
from contextlib import closing
import re
import sqlite3

from .convert import require


def verify_contract(db):
    """Exercise the actual target DDL with collisions, even if all real pools are empty."""
    keys = {
        "reward_pools": ["desk", "id"],
        "reward_shares": ["desk", "pool_id", "github_uid"],
        "consumed_recover_challenges": ["desk", "challenge_hash"],
    }
    for table, expected in keys.items():
        pk = sorted((r[5], r[1]) for r in db.execute(f"PRAGMA table_info({table})") if r[5])
        require([name for _, name in pk] == expected, f"{table} 复合主键异常")
    for index, expected in (
        ("consumed_recover_challenges_expires", ["desk", "expires_at"]),
        ("pool_submissions", ["desk", "reward_pool_id", "received_at"]),
        ("shared_receipt", ["desk", "receipt_id"]),
    ):
        actual = [row[2] for row in db.execute(f"PRAGMA index_info({index})")]
        require(actual == expected, f"{index} 索引结构异常")
    refs = [row for row in db.execute("PRAGMA foreign_key_list(reward_shares)") if row[2] == "reward_pools"]
    require(len({r[0] for r in refs}) == 1 and {r[3:5] for r in refs} == {("desk", "desk"), ("pool_id", "id")},
            "奖池份额缺少同桌复合外键")

    with closing(sqlite3.connect(":memory:")) as probe:
        probe.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE desks(slug TEXT PRIMARY KEY);
            INSERT INTO desks VALUES ('a'),('b');
        """)
        for name in ("goldbach_leases", *keys, "shared_receipt", "public_reward_pools", "posted_reward_shares"):
            row = db.execute("SELECT sql FROM sqlite_schema WHERE name=?", (name,)).fetchone()
            require(row, f"缺少核心库结构 {name}")
            probe.execute(row[0])
        for desk in ("a", "b"):
            probe.execute("""
                INSERT INTO goldbach_leases(desk,lease_seq,token_hash,gap,statement_sha256,handle,
                    ip_key,claimed_at,expires_at,absolute_expires_at,receipt_id,reward_pool_id,github_uid)
                VALUES(?,1,'token','gap','sha',?,'ip',0,1,2,'receipt',1,5)
            """, (desk, desk))
            probe.execute("INSERT INTO consumed_recover_challenges VALUES(?,'challenge',10,1)", (desk,))
            probe.execute("""
                INSERT INTO reward_pools(desk,id,target,version,opener,finalized_at)
                VALUES(?,1,'gap','v','receipt',?)
            """, (desk, 3601 if desk == "a" else None))
            probe.execute("INSERT INTO reward_shares VALUES(?,1,5,'receipt',1,2)", (desk,))
        require(probe.execute("SELECT desk,opener_handle FROM public_reward_pools ORDER BY desk")
                .fetchall() == [("a", "a"), ("b", "b")], "公开奖池视图跨桌或丢行")
        require(probe.execute("SELECT desk,handle,credit FROM posted_reward_shares")
                .fetchall() == [("a", "a", 0.5)], "奖励份额视图跨桌或结算条件异常")
        probe.execute("INSERT OR IGNORE INTO consumed_recover_challenges VALUES('a','challenge',11,2)")
        require(probe.execute("SELECT changes()").fetchone() == (0,), "同桌找回凭据未去重")
        probe.execute("""
            INSERT OR IGNORE INTO goldbach_leases(desk,lease_seq,token_hash,gap,statement_sha256,
                handle,ip_key,claimed_at,expires_at,absolute_expires_at,receipt_id)
            VALUES('a',2,'another','g','sha','a','ip',0,1,2,'receipt')
        """)
        require(probe.execute("SELECT changes()").fetchone() == (0,), "同桌奖池回执未去重")
    return {"cross_desk_views": "ok", "receipt_uniqueness": "ok", "recovery_uniqueness": "ok",
            "composite_pool_fk": "ok"}


def desk_risks(db, desk=None, *, recovery=True):
    """Return identities only to the in-process comparator. Persist aggregate counts only."""
    def rows(table, columns):
        sql = f"SELECT {columns} FROM {table}"
        return db.execute(sql + " WHERE desk=?", (desk,)) if desk else db.execute(sql)

    pools = {key: (opener, points, finalized) for key, opener, points, finalized in
             rows("reward_pools", "id,opener,points,finalized_at")}
    receipts = {}
    risks = set()
    for token, pool, receipt, uid, verdict in rows(
            "goldbach_leases", "token_hash,reward_pool_id,receipt_id,github_uid,verdict"):
        if pool is not None and pool not in pools:
            risks.add(("lease_without_pool", token, pool))
        if receipt is not None:
            receipts[receipt] = (pool, uid, verdict)
    shares = list(rows("reward_shares", "pool_id,github_uid,submission,numerator,denominator"))
    size = Counter(row[0] for row in shares)
    for pool, (opener, _, finalized) in pools.items():
        if opener is not None and (opener not in receipts or receipts[opener][0] != pool):
            risks.add(("unmatched_opener", pool, opener))
        if finalized is not None and not size[pool]:
            risks.add(("finalized_without_shares", pool))
    for pool, uid, receipt, numerator, denominator in shares:
        require(pool in pools, "奖池份额引用不存在的同桌奖池")
        if receipts.get(receipt) != (pool, uid, "ACCEPTED"):
            risks.add(("unmatched_share_receipt", pool, uid, receipt))
        if pools[pool][1] != numerator or denominator != size[pool]:
            risks.add(("unexpected_share_fraction", pool, uid, numerator, denominator))
        if pools[pool][2] is None:
            risks.add(("unfinalized_share", pool, uid))
    challenges = 0
    if recovery:
        for key, expires, consumed in rows("consumed_recover_challenges", "challenge_hash,expires_at,consumed_at"):
            challenges += 1
            if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
                risks.add(("unexpected_challenge_hash", key))
            if type(expires) is not int or type(consumed) is not int or not 0 < expires - consumed <= 600:
                risks.add(("unexpected_challenge_window", key))
    return risks, {"pools": len(pools), "shares": len(shares), "consumed_challenges": challenges,
                   "existing_warnings": dict(Counter(r[0] for r in risks))}


def check_desk(source, target, desk, missing_recovery):
    old, info = desk_risks(source, recovery=not missing_recovery)
    new, current = desk_risks(target, desk)
    require(old == new and info == current, f"{desk} 奖池或找回凭据关联有差异")
    return info
