#!/usr/bin/env python3
"""Compare frozen 21/3 DB layouts on local, disposable WAL copies. No web process."""
import argparse
from contextlib import closing, ExitStack
import hashlib
import json
from math import ceil
import multiprocessing as mp
import os
from pathlib import Path
import platform
import random
import shutil
import sqlite3
from statistics import median
import tempfile
import time

if __package__:
    from .sqlite_3db import files
else:
    from sqlite_3db import files


CORE, ACTIVITY, GRAPH = "goldbach.sqlite3", "activity.sqlite3", "fact-graph.sqlite"
ROLES = {"job": "platform", "lease_main": "verdicts", "lease_other": "erdos",
         "heartbeat": "task-display", "page": "page-views", "click": "link-clicks"}
TARGET = {"platform": CORE, "verdicts": CORE, "erdos": CORE, "task-display": ACTIVITY,
          "page-views": ACTIVITY, "link-clicks": ACTIVITY, "fact-graph": GRAPH}
UID = 999999999997
DAY = "2099-01-01"
CLOCK = 4070908800
TIMER = time.perf_counter_ns


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def load_paths(root, merged):
    state = root / "state"
    old, hashes = files.inputs(state, state / "control-plane/platform.sqlite3",
                               root / "content/current/fact-graph.sqlite")
    new = {name: merged / name for name in (CORE, ACTIVITY, GRAPH)}
    for name, path in new.items():
        check(path.is_file() and not path.is_symlink(), "Invalid target " + name)
        for suffix in ("-wal", "-journal", "-shm"):
            check(not os.path.lexists(str(path) + suffix), "Use closed target snapshots without sidecars")
        hashes[name] = files.digest(path)
    return old, new, hashes


def connection(path):
    db = sqlite3.connect(path.as_uri() + "?mode=rw", timeout=10, uri=True, isolation_level=None)
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA wal_autocheckpoint=1000")
    return db


def copies(directory, sources, merged, graph=False):
    paths = {}
    for key, dest in TARGET.items():
        if key == "fact-graph" and not graph:
            continue
        source = sources[dest if merged else key]
        path = directory / source.name
        if not path.exists():
            shutil.copyfile(source, path)
            if key != "fact-graph":
                with closing(connection(path)) as db:
                    check(db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",), "WAL unavailable")
        paths[key] = path
    return paths


def stats(ns):
    ordered = sorted(ns)
    return {k: round(ordered[ceil(len(ns)*p)-1] / 1e6, 6)
            for k, p in (("p50", .50), ("p95", .95), ("p99", .99), ("max", 1))}


def reads(old_paths, new_paths, rounds):
    with ExitStack() as stack:
        def connect(paths):
            dbs = {}
            for key, path in paths.items():
                if path not in dbs:
                    db = (sqlite3.connect(path.as_uri() + "?immutable=1&mode=ro", uri=True)
                          if key == "fact-graph" else connection(path))
                    dbs[path] = stack.enter_context(closing(db))
            return {k: dbs[p] for k, p in paths.items()}

        old, new = connect(old_paths), connect(new_paths)
        now = old["task-display"].execute("SELECT max(renewed_at) FROM task_display_leases").fetchone()[0]
        main = old["verdicts"]
        top = main.execute("SELECT gap FROM goldbach_leases GROUP BY gap ORDER BY count(*) DESC,gap LIMIT 1").fetchone()[0]
        auth = main.execute("SELECT pr,head,handle,gap,run_id FROM goldbach_leases WHERE pr=0 AND run_id IS NOT NULL "
                            "ORDER BY rowid DESC LIMIT 1").fetchone()
        token = main.execute("SELECT token_hash FROM goldbach_leases ORDER BY rowid DESC LIMIT 1").fetchone()
        cursor = main.execute("SELECT max(rowid)/2 FROM goldbach_leases").fetchone()
        job = old["platform"].execute("SELECT id FROM jobs WHERE state='running' ORDER BY id LIMIT 1").fetchone()
        # @desk and @seq are the only differences between the two desk projections.
        cases = [
            ("token", "verdicts", "SELECT gap,claimed_at,expires_at FROM goldbach_leases WHERE @desk token_hash=?", token, 400),
            ("token_reopen", "verdicts", "SELECT gap,claimed_at,expires_at FROM goldbach_leases WHERE @desk token_hash=?", token, 80),
            ("authorize_direct", "verdicts", """SELECT token_hash,verdict FROM goldbach_leases
                WHERE @desk pr=? AND head=? AND handle=? AND gap=?
                ORDER BY (run_id=?) DESC,claimed_at DESC,@seq DESC LIMIT 1""", auth, 200),
            ("popular_gap", "verdicts", """SELECT github_uid,lower(handle),submitted_at,direct_submission,
                reward_pool_id,received_at,released_at,finished_at,verdict,expires_at
                FROM goldbach_leases WHERE @desk gap=? ORDER BY @seq""", (top,), 60),
            ("cursor20", "verdicts", "SELECT @seq,gap,pr,head,handle FROM goldbach_leases WHERE @desk @seq>? ORDER BY @seq LIMIT 20", cursor, 200),
            ("open_leases", "verdicts", """SELECT DISTINCT gap FROM goldbach_leases WHERE @desk released_at IS NULL
                AND finished_at IS NULL AND +run_id IS NULL AND expires_at>? AND reward_pool_id IS NULL ORDER BY gap""", (now,), 40),
            ("check_queue", "verdicts", """SELECT 1 FROM goldbach_leases WHERE @desk pr>0 AND +run_id IS NULL
                AND released_at IS NULL AND expires_at>? AND (last_polled_at IS NULL OR last_polled_at<=?) LIMIT 1""",
             (now, now - 30), 16),
            ("accepted_aggregate", "verdicts", """SELECT handle,count(*),sum(coalesce(points,1)),max(finished_at)
                FROM goldbach_leases WHERE @desk reward_pool_id IS NULL AND kind!='cut'
                AND verdict='ACCEPTED' AND run_id IS NOT NULL AND finished_at<=?
                GROUP BY handle ORDER BY handle""", (now,), 12),
            ("other_desk", "erdos", """SELECT handle,count(*),max(finished_at) FROM goldbach_leases
                WHERE @desk verdict='ACCEPTED' AND run_id IS NOT NULL GROUP BY handle ORDER BY handle""", (), 80),
            ("task_list", "platform", """SELECT id,module,updated_at FROM tasks WHERE desk='goldbach'
                AND status='open' ORDER BY updated_at DESC,id LIMIT 30""", (), 50),
            ("job", "platform", "SELECT state,stage,lease_expires_at FROM jobs WHERE id=?", job, 300),
            ("display", "task-display", """SELECT gap,statement_sha256,count(*) FROM task_display_leases
                WHERE desk='goldbach' AND expires_at>? GROUP BY gap,statement_sha256 ORDER BY gap,statement_sha256""", (now,), 200),
            ("visitor_daily", "page-views", "SELECT day,count(*) FROM visitor_ips_daily GROUP BY day ORDER BY day DESC LIMIT 7", (), 40),
            ("graph_top", "fact-graph", "SELECT * FROM nodes ORDER BY out_degree DESC,in_degree DESC,id LIMIT 20", (), 100),
        ]
        result = {}
        for name, key, sql, args, iterations in cases:
            desk = "goldbach" if key == "verdicts" else key
            def statement(merged):
                query = sql.replace("@desk", "desk=? AND" if merged else "").replace("@seq", "lease_seq" if merged else "rowid")
                params = ((desk,) if merged and "@desk" in sql else ()) + args
                return query, params
            sides = {"old": (old[key], *statement(False)), "new": (new[key], *statement(True))}
            reference = old[key].execute(*statement(False)).fetchall()
            item = {"rows": len(reference), "iterations_per_round": iterations, "plans": {}, "rounds": []}
            for side, (db, query, params) in sides.items():
                check(db.execute(query, params).fetchall() == reference, name + " read mismatch")
                item["plans"][side] = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + query, params)]
            for r in range(rounds):
                pair = {}
                for side in (("old", "new") if r % 2 == 0 else ("new", "old")):
                    db, query, params = sides[side]
                    db.execute(query, params).fetchall()
                    path = (old_paths if side == "old" else new_paths)[key]
                    samples = []
                    for _ in range(iterations):
                        start = TIMER()
                        if name == "token_reopen":
                            with closing(connection(path)) as opened:
                                rows = opened.execute(query, params).fetchall()
                        else:
                            rows = db.execute(query, params).fetchall()
                        samples.append(TIMER() - start)
                        check(rows == reference, name + " changed during read")
                    pair[side] = stats(samples)
                item["rounds"].append(pair)
            result[name] = item
        return {"snapshot_clock": now, "queries": result}


def setup(paths):
    with closing(connection(paths["platform"])) as db:
        job = db.execute("SELECT id FROM jobs WHERE state='running' ORDER BY id LIMIT 1").fetchone()[0]
    with closing(connection(paths["task-display"])) as db:
        lease = db.execute("""INSERT INTO task_display_leases
            (github_uid,desk,gap,statement_sha256,created_at,renewed_at,expires_at,handle)
            VALUES (?,'goldbach','bench','sha',?,?,?,'bench')""", (UID, CLOCK, CLOCK, CLOCK + 180)).lastrowid
    return job, lease


def transaction(db, role, i, merged, fixture):
    job, lease = fixture
    if role == "job":
        db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        check(db.execute("UPDATE jobs SET lease_expires_at=?,stage='bench' WHERE id=?",
                         (CLOCK + i + 120, job)).rowcount == 1, "job lost")
    elif role.startswith("lease_"):
        desk = "goldbach" if role == "lease_main" else "erdos"
        args = (hashlib.sha256(f"bench-{i}".encode()).hexdigest(), f"bench-{i%101}",
                "0"*64, "bench", "bench", CLOCK+i, CLOCK+i+60, CLOCK+i+3600)
        cols = "token_hash,gap,statement_sha256,handle,ip_key,claimed_at,expires_at,absolute_expires_at"
        if merged:
            seq = db.execute("""UPDATE desk_sequences SET last_id=last_id+1 WHERE desk=?
                              AND entity='goldbach_leases' RETURNING last_id""", (desk,)).fetchone()[0]
            db.execute(f"INSERT INTO goldbach_leases(desk,lease_seq,{cols}) VALUES(?,?,?,?,?,?,?,?,?,?)", (desk, seq, *args))
        else:
            db.execute(f"INSERT INTO goldbach_leases({cols}) VALUES(?,?,?,?,?,?,?,?)", args)
    elif role == "heartbeat":
        now = CLOCK + i*60
        row = db.execute("""UPDATE task_display_leases SET handle='bench',
            renewed_at=max(renewed_at,?),expires_at=max(expires_at,?)
            WHERE lease_id=? AND github_uid=? AND desk='goldbach' AND expires_at>?
            RETURNING lease_id,gap,statement_sha256,created_at,renewed_at,expires_at,credited_hours""",
                         (now, now+180, lease, UID, now)).fetchone()
        check(row is not None, "expired synthetic lease")
        hours = (row[4] - row[3]) // 3600
        if hours > row[6]:
            db.execute("""INSERT OR IGNORE INTO display_heartbeat_credits
                (desk,lease_id,hour_index,github_uid,handle,gap,points,credited_at)
                VALUES('goldbach',?,?,?,'bench','bench',1,?)""", (lease, hours, UID, now))
            db.execute("UPDATE task_display_leases SET credited_hours=? WHERE lease_id=?", (hours, lease))
        points = db.execute("SELECT coalesce(sum(points),0) FROM display_heartbeat_credits WHERE desk='goldbach' AND github_uid=?", (UID,)).fetchone()[0]
        check(points == hours, "credit mismatch")
        db.execute("""SELECT count(*) FROM task_display_leases WHERE desk='goldbach'
                      AND gap='bench' AND statement_sha256='sha' AND expires_at>?""", (now,)).fetchone()
    elif role == "page":
        digest = hashlib.sha256(f"visitor-{i%160}".encode()).digest()
        db.execute("UPDATE page_views SET total=total+1 WHERE source='live'")
        db.execute("INSERT INTO page_views_daily VALUES(?,1) ON CONFLICT(day) DO UPDATE SET total=total+1", (DAY,))
        db.execute("INSERT OR IGNORE INTO visitor_ips VALUES(?)", (digest,))
        db.execute("INSERT OR IGNORE INTO visitor_ips_daily VALUES(?,?)", (DAY,digest))
    else:
        db.execute("INSERT INTO link_clicks VALUES('bench',1) ON CONFLICT(key) DO UPDATE SET total=total+1")
        db.execute("""INSERT INTO link_clicks_daily VALUES(?,'bench',1)
                   ON CONFLICT(day,key) DO UPDATE SET total=total+1""", (DAY,))


def init_worker(barrier):
    global START
    START = barrier


def worker(task):
    role, path, merged, count, pace, seed, fixture = task
    rng = random.Random(seed + list(ROLES).index(role))
    # Same jitter and number of arrivals on both layouts. Never skip a late request.
    offsets = [int((i + rng.random()) * 1e9 / pace) if pace else 0 for i in range(count)]
    elapsed, waits, response = [], [], []
    with closing(connection(path)) as db:
        db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        START.wait(timeout=30)
        start = TIMER()
        for i, offset in enumerate(offsets, 1):
            due = start + offset
            remaining = due - TIMER()
            if remaining > 0:
                time.sleep(remaining / 1e9)
            t = TIMER()
            db.execute("BEGIN IMMEDIATE")
            locked = TIMER()
            transaction(db, role, i, merged, fixture)
            db.execute("COMMIT")
            end = TIMER()
            elapsed.append(end-t)
            waits.append(locked-t)
            response.append(end-due if pace else end-t)
        # Capture end before closing the last connection (which may checkpoint).
        timing = {"tx_ms": stats(elapsed), "begin_ms": stats(waits), "response_ms": stats(response),
                  "over_1ms": sum(t > 1000000 for t in elapsed),
                  "over_10ms": sum(t > 10000000 for t in elapsed),
                  "begin_over_1ms": sum(t > 1000000 for t in waits)}
        return role, start, end, timing


def final_state(paths, merged, count, fixture):
    job, lease = fixture
    state = {}
    for role, key in ROLES.items():
        with closing(connection(paths[key])) as db:
            if role.startswith("lease_"):
                desk = "goldbach" if role == "lease_main" else "erdos"
                seq = "lease_seq" if merged else "rowid"
                query = f"""SELECT {seq},token_hash,gap,statement_sha256,handle,ip_key,claimed_at,
                         expires_at,absolute_expires_at FROM goldbach_leases WHERE claimed_at>?
                         """ + (" AND desk=?" if merged else "") + f" ORDER BY {seq}"
                state[role] = db.execute(query, (CLOCK,desk) if merged else (CLOCK,)).fetchall()
                check(len(state[role]) == count, "lease count")
                if merged:
                    actual = db.execute("SELECT last_id FROM desk_sequences WHERE desk=? AND entity='goldbach_leases'", (desk,)).fetchone()[0]
                    check(actual == state[role][-1][0], "incorrect sequence")
            elif role == "job":
                state[role] = db.execute("SELECT lease_expires_at,stage FROM jobs WHERE id=?", (job,)).fetchone()
                check(state[role] == (CLOCK+count+120, "bench"), "job state")
            elif role == "heartbeat":
                state[role] = db.execute("SELECT * FROM task_display_leases WHERE lease_id=?", (lease,)).fetchone()
                state["credits"] = db.execute("SELECT * FROM display_heartbeat_credits WHERE lease_id=? ORDER BY hour_index", (lease,)).fetchall()
                check(len(state["credits"]) == count//60, "credited hours")
            elif role == "page":
                state[role] = db.execute("SELECT total FROM page_views_daily WHERE day=?", (DAY,)).fetchone()
                state["total"] = db.execute("SELECT total FROM page_views WHERE source='live'").fetchone()
                state["visitors"] = db.execute("SELECT digest FROM visitor_ips_daily WHERE day=? ORDER BY digest", (DAY,)).fetchall()
                check(state[role] == (count,) and len(state["visitors"]) == min(count,160), "page counters")
            else:
                state[role] = db.execute("SELECT total FROM link_clicks_daily WHERE day=? AND key='bench'", (DAY,)).fetchone()
                state["click_total"] = db.execute("SELECT total FROM link_clicks WHERE key='bench'").fetchone()
                check(state[role] == state["click_total"] == (count,), "click counters")
    return state


def writes(workdir, old, new, rounds, pool, count, pace):
    results = []
    for r in range(rounds):
        pair, states = {}, {}
        for side in (("old", "new") if r % 2 == 0 else ("new", "old")):
            merged = side == "new"
            with tempfile.TemporaryDirectory(dir=workdir) as temp:
                paths = copies(Path(temp), new if merged else old, merged)
                fixture = setup(paths)
                tasks = [(role, paths[key], merged, count, pace, 100*r, fixture)
                         for role, key in ROLES.items()]
                samples = pool.map(worker, tasks, chunksize=1)
                duration = (max(x[2] for x in samples) - min(x[1] for x in samples)) / 1e9
                pair[side] = {"tps": round(count*len(tasks)/duration, 2), "seconds": duration,
                              "roles": {role: timing for role, _, _, timing in samples}}
                states[side] = final_state(paths, merged, count, fixture)
        check(states["old"] == states["new"], "post-write state mismatch")
        results.append(pair)
        print(f"rate={pace or 'max'} round={r+1} old={pair['old']['tps']} new={pair['new']['tps']} TPS", flush=True)
    return {"per_worker_per_second": pace, "per_worker_count": count,
            "end_states_equal": True, "rounds": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup-root", type=Path, required=True)
    parser.add_argument("--merged-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=6)
    args = parser.parse_args()
    root, merged = args.backup_root.resolve(), args.merged_dir.resolve()
    report = files.safe_output(args.report.absolute(), (root, merged))
    check(args.rounds >= 2 and args.rounds % 2 == 0, "Use an even number of rounds")
    old, new, before = load_paths(root, merged)
    data = {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "platform": platform.system(), "arch": platform.machine(), "rounds": args.rounds,
            "config": {"journal": "WAL", "synchronous": "NORMAL", "busy_timeout_ms": 10000,
                       "wal_autocheckpoint": 1000, "foreign_keys": True},
            "bytes": {k: sum(p.stat().st_size for p in paths.values()) for k, paths in (("old",old), ("new",new))}}
    with tempfile.TemporaryDirectory(dir=report.parent) as temp:
        tmp = Path(temp)
        a, b = tmp / "old", tmp / "new"
        a.mkdir()
        b.mkdir()
        data["read"] = reads(copies(a, old, False, True), copies(b, new, True, True), args.rounds)
        for name, item in data["read"]["queries"].items():
            print(name, *(round(median(r[s]["p95"] for r in item["rounds"]),5) for s in ("old","new")), flush=True)
        ctx = mp.get_context("spawn")
        with ctx.Pool(len(ROLES), initializer=init_worker, initargs=(ctx.Barrier(len(ROLES)),)) as pool:
            data["paced"] = writes(tmp, old, new, args.rounds, pool, 240, 150)
            data["burst"] = writes(tmp, old, new, args.rounds, pool, 1500, 0)
    check(load_paths(root, merged)[2] == before, "Inputs changed")
    data["inputs_unchanged"] = True
    data["input_sha256"] = before
    with report.open("x", encoding="utf-8") as fp:
        json.dump(data, fp, indent=2)
        fp.write("\n")


if __name__ == "__main__":
    os.umask(0o077)
    main()
