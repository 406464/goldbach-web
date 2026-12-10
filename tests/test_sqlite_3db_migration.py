"""End-to-end tests use only generated, disposable databases."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from ops import migrate_sqlite_3db as cli
from ops.sqlite_3db import audit, convert, files, schema


class SnapshotFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.parent = Path(folder.name).resolve()
        self.root = self.parent / "备份 #1?"
        self.state = self.root / "state"
        self.platform = self.state / "control-plane/platform.sqlite3"
        self.graph = self.root / "content/current/fact-graph.sqlite"
        self.out = self.parent / "new"
        self.paths = {s: self.state / (s + ".sqlite3") for s in schema.SOURCES}
        self.paths.update({"platform": self.platform, "fact-graph": self.graph})
        for name, path in self.paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as db, db:
                if name == "platform":  # WAL header, but no unmerged frames after close.
                    db.execute("PRAGMA journal_mode=WAL")
                schema.create_empty(db, name, include_recovery=name == "erdos")
                if name == "platform":
                    db.executemany("INSERT INTO desks(slug,title_zh,title_en,created_at) VALUES(?,'','',0)",
                                   [(convert.slug(s),) for s in schema.DESKS])
                elif name == "fact-graph":
                    db.executemany("INSERT INTO meta VALUES(?,?)", [
                        ("built_at", "2026-12-07T12:00:00Z"), ("node_count", "0"), ("edge_count", "0")])
        self.archive = self.state / "archive/old.sqlite3"
        self.archive.parent.mkdir()
        self.archive.write_bytes(b"never touch")

    def edit(self, name, sql):
        with closing(sqlite3.connect(self.paths[name])) as db:
            db.executescript(sql)

    def migrate(self):
        return cli.migrate(self.state, self.platform, self.graph, self.out, self.root)

    def snapshot(self):
        return {p: files.digest(p) for p in self.root.rglob("*") if p.is_file()}

    def assert_clean(self):
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.parent.glob(".3db-*")))



class MigrationTests(SnapshotFixture):
    def test_round_trip_data_cursors_history_and_sequences(self):
        for desk in ("verdicts", "erdos"):
            self.edit(desk, """
                INSERT INTO goldbach_leases(rowid,token_hash,gap,statement_sha256,handle,ip_key,
                    claimed_at,expires_at,absolute_expires_at,model,target_module,receipt_id)
                VALUES(72,'token','g','sha','h','k',0,1,2,'model','module','r');
                INSERT INTO reward_pools(id,target,version,opener,opened_at,closes_at,finalized_at)
                VALUES(8,'g','v','r',0,3600,3600);
                INSERT INTO reward_shares VALUES(8,4,'r',1,2);
                INSERT INTO reductions VALUES(7,'g','m','done',NULL);
                INSERT INTO point_adjustments(id,handle,points,reason,effective_at,created_at)
                VALUES(900,'h',-1,'r',1,1);
                DELETE FROM point_adjustments;
            """)
        self.edit("erdos", "INSERT INTO consumed_recover_challenges VALUES('hash',9,3)")
        self.edit("task-display", """
            INSERT INTO display_heartbeat_credits(desk,lease_id,hour_index,github_uid,handle,gap,credited_at)
            VALUES('goldbach',476,1,7,'h','g',1);
            INSERT INTO sqlite_sequence(name,seq) VALUES('task_display_leases',42);
        """)
        self.edit("github-device", "INSERT INTO device_starts(rowid,network,started) VALUES(851,'n',1)")
        self.edit("platform", """
            INSERT INTO actors(id,handle,created_at) VALUES(4,'a',0);
            UPDATE sqlite_sequence SET seq=18 WHERE name='actors';
        """)
        Path(str(self.graph) + "-wal").touch()
        before = self.snapshot()
        report = self.migrate()
        self.assertEqual(before, self.snapshot())
        self.assertEqual(report["source_sha256_before"], report["source_sha256_after"])
        self.assertEqual(len(report["sources"]), 21)
        core = report["outputs"][convert.CORE]
        self.assertEqual(core["statistics"]["command"], "ANALYZE main")
        self.assertEqual(core["statistics"]["populated_tables"],
                         sum(n > 0 for n in core["table_rows"].values()))
        self.assertGreaterEqual(core["statistics"]["stat1_rows"], core["statistics"]["populated_tables"])
        self.assertEqual(set(core["reward_recovery_contract"].values()), {"ok"})
        self.assertEqual(report["sources"]["erdos"]["reward_recovery"]["consumed_challenges"], 1)
        self.assertEqual(report["sources"]["verdicts"]["reward_recovery"]["consumed_challenges"], 0)
        self.assertEqual(report["sources"]["erdos"]["reward_recovery"]["shares"], 1)
        self.assertEqual(sum("split" in r for r in report["sources"].values()), 20)
        self.assertEqual(len(list(self.out.iterdir())), 4)
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.out / convert.GRAPH).stat().st_mode & 0o777, 0o400)
        self.assertEqual(files.digest(self.graph), files.digest(self.out / convert.GRAPH))
        self.assertEqual(json.loads((self.out / "report.json").read_text()), report)
        with convert.reader(self.out / convert.CORE) as db:
            self.assertEqual(len(convert.tables(db)), 52)
            self.assertEqual(db.execute("SELECT desk,lease_seq,model,target_module FROM goldbach_leases "
                                        "ORDER BY desk").fetchall(),
                             [("erdos", 72, "model", "module"), ("goldbach", 72, "model", "module")])
            self.assertEqual(db.execute("SELECT credit FROM posted_reward_shares").fetchall(), [(0.5,)] * 2)
            self.assertEqual(db.execute("SELECT count(*) FROM desk_reductions").fetchone(), (2,))
            self.assertEqual(db.execute("SELECT count(*) FROM reductions").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT desk FROM consumed_recover_challenges").fetchall(), [("erdos",)])
            self.assertEqual(db.execute("SELECT rowid FROM device_starts").fetchone(), (851,))
            self.assertEqual(dict(db.execute("SELECT entity,last_id FROM desk_sequences WHERE desk='goldbach'")),
                             dict(point_adjustments=900, reward_pools=8, goldbach_leases=72,
                                  additional_proofs=0, dynamic_task_audit=0))
            self.assertEqual(convert.sequences(db)["actors"], 18)
        with closing(sqlite3.connect(self.out / convert.ACTIVITY)) as db:
            self.assertEqual(len(convert.tables(db)), 10)
            self.assertEqual(db.execute("""INSERT INTO task_display_leases
                (github_uid,desk,gap,statement_sha256,created_at,renewed_at,expires_at)
                VALUES(7,'goldbach','g','sha',0,0,1)""").lastrowid, 477)
            self.assertEqual(db.execute("SELECT sum(points) FROM display_heartbeat_credits").fetchone(), (1,))

    def test_explicit_cli_and_repeated_runs(self):
        self.assertEqual(cli.main(["--state-dir", str(self.state), "--platform", str(self.platform),
                                   "--fact-graph", str(self.graph), "--output", str(self.out)]), 0)
        second = self.parent / "second"
        self.assertEqual(cli.main(["--backup-root", str(self.root), "--output", str(second)]), 0)
        for name in (convert.CORE, convert.ACTIVITY, convert.GRAPH):
            self.assertEqual(files.digest(self.out / name), files.digest(second / name))
        with self.assertRaises(FileExistsError):
            self.migrate()

    def test_existing_in_place_or_aliased_output(self):
        alias = self.parent / "alias"
        alias.symlink_to(self.state, target_is_directory=True)
        empty = self.parent / "existing"
        empty.mkdir()
        dangling = self.parent / "broken"
        dangling.symlink_to(self.parent / "absent")
        for output in (empty, self.graph, self.root / "new", alias / "nested", dangling):
            with self.subTest(output=output), self.assertRaises((FileExistsError, ValueError)):
                cli.migrate(self.state, self.platform, self.graph, output, self.root)
        self.assertTrue(empty.is_dir())
        self.assertTrue(dangling.is_symlink())
        self.assert_clean()

    def test_alias_of_state_cannot_bypass_backup_root_guard(self):
        alias = self.parent / "state-link"
        alias.symlink_to(self.state, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "隔离"):
            cli.migrate(alias, self.platform, self.graph, self.root / "new")
        self.assertFalse((self.root / "new").exists())

    def test_reject_live_wal_without_modifying_it(self):
        with closing(sqlite3.connect(self.paths["page-views"])) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("INSERT INTO page_views VALUES('sample',1)")
            writer.commit()
            before = self.snapshot()
            self.assertTrue(Path(str(self.paths["page-views"]) + "-wal").stat().st_size)
            with self.assertRaisesRegex(ValueError, "未合并日志"):
                self.migrate()
            self.assertEqual(before, self.snapshot())
        self.assert_clean()

    def test_reject_unknown_missing_and_corrupt_database(self):
        extra = self.state / "unknown.sqlite3"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "未知源库"):
            self.migrate()
        extra.unlink()
        self.paths["page-views"].unlink()
        with self.assertRaisesRegex(ValueError, "缺少源库"):
            self.migrate()
        self.paths["page-views"].write_bytes(b"not a real database")
        with self.assertRaises(sqlite3.DatabaseError):
            self.migrate()
        self.assert_clean()

    def test_reject_fresh_desk_in_historical_batch(self):
        self.edit("erdos", "DROP TABLE dynamic_tasks; DROP TABLE dynamic_routes; DROP TABLE dynamic_task_audit")
        with self.assertRaisesRegex(ValueError, "历史表清单"):
            self.migrate()
        self.assert_clean()

    def test_reject_slug_mismatch(self):
        self.edit("platform", "UPDATE desks SET slug='wrong' WHERE slug='goldbach'")
        with self.assertRaisesRegex(ValueError, "desks.slug"):
            self.migrate()
        self.assert_clean()

    def test_reject_dangling_graph_edge_even_without_declared_fk(self):
        self.edit("fact-graph", "UPDATE meta SET value='1' WHERE key='edge_count';"
                               "INSERT INTO edges VALUES('a','b','k')")
        with self.assertRaisesRegex(ValueError, "悬空边"):
            self.migrate()
        self.assert_clean()

    def test_reject_invalid_pool_reference(self):
        self.edit("erdos", "INSERT INTO reward_shares VALUES(88,1,'r',1,2)")
        with self.assertRaisesRegex(ValueError, "外键"):
            self.migrate()
        self.assert_clean()

    def test_changed_source_at_final_check_is_fatal(self):
        verify = audit.verify

        def simulate_writer(*args):
            result = verify(*args)
            self.edit("link-clicks", "INSERT INTO link_clicks VALUES('changed',1)")
            return result

        with patch.object(audit, "verify", side_effect=simulate_writer), self.assertRaisesRegex(ValueError, "已变化"):
            self.migrate()
        self.assert_clean()

    def test_corrupted_target_rolls_back_whole_batch(self):
        self.edit("link-clicks", "INSERT INTO link_clicks VALUES('x',3)")
        build = convert.build

        def corrupt(paths, directory, records):
            build(paths, directory, records)
            with closing(sqlite3.connect(directory / convert.ACTIVITY)) as db, db:
                db.execute("UPDATE link_clicks SET total=4")

        with patch.object(convert, "build", side_effect=corrupt), self.assertRaisesRegex(ValueError, "内容不一致"):
            self.migrate()
        self.assert_clean()

    def test_empty_pools_and_existing_suspicious_receipts_are_reported_without_repairs(self):
        self.edit("erdos", """
            INSERT INTO reward_pools(id,target,version,opener) VALUES(4,'g','v','absent');
            INSERT INTO consumed_recover_challenges VALUES('legacy',100,101);
        """)
        before = self.snapshot()
        report = self.migrate()
        self.assertEqual(before, self.snapshot())
        self.assertEqual(report["sources"]["verdicts"]["reward_recovery"],
                         dict(pools=0, shares=0, consumed_challenges=0, existing_warnings={}))
        self.assertEqual(report["sources"]["erdos"]["reward_recovery"]["existing_warnings"],
                         dict(unmatched_opener=1, unexpected_challenge_hash=1, unexpected_challenge_window=1))
        with convert.reader(self.out / convert.CORE) as db:
            self.assertEqual(db.execute("SELECT opener FROM reward_pools").fetchone(), ("absent",))

    def test_reject_corrupt_statistics_or_target_structure_even_with_empty_pools(self):
        build = convert.build
        for sql, error in (
            ("DELETE FROM sqlite_stat1 WHERE tbl='desk_sequences'", "ANALYZE"),
            ("DROP INDEX consumed_recover_challenges_expires", "索引结构"),
            ("DROP INDEX shared_receipt; CREATE INDEX shared_receipt ON goldbach_leases(desk, receipt_id)",
             "同桌奖池回执"),
            ("DROP VIEW public_reward_pools; CREATE VIEW public_reward_pools AS "
             "SELECT p.*,l.handle AS opener_handle FROM reward_pools p "
             "LEFT JOIN goldbach_leases l ON l.receipt_id=p.opener", "公开奖池视图"),
        ):
            def corrupt(paths, directory, records):
                build(paths, directory, records)
                with closing(sqlite3.connect(directory / convert.CORE)) as db:
                    db.executescript(sql)

            with self.subTest(sql=sql), patch.object(convert, "build", side_effect=corrupt):
                with self.assertRaisesRegex(ValueError, error):
                    self.migrate()
                self.assert_clean()

    def test_equal_count_replacement_of_risky_receipt_blocks_publication(self):
        self.edit("verdicts", "INSERT INTO reward_pools(id,target,version,opener) VALUES(1,'g','v','old')")
        build = convert.build

        def replace(paths, directory, records):
            build(paths, directory, records)
            with closing(sqlite3.connect(directory / convert.CORE)) as db, db:
                db.execute("UPDATE reward_pools SET opener='new'")

        with patch.object(convert, "build", side_effect=replace), self.assertRaisesRegex(ValueError, "关联有差异"):
            self.migrate()
        self.assert_clean()

    def test_concurrent_empty_directory_is_not_overwritten(self):
        with self.assertRaises(FileExistsError):
            with files.batch(self.out) as temp:
                (temp / "report.json").write_text("{}")
                self.out.mkdir()
                original = self.out.stat().st_ino
        self.assertEqual(self.out.stat().st_ino, original)
        self.assertFalse(list(self.out.iterdir()))
        self.assertFalse(list(self.parent.glob(".3db-*")))
