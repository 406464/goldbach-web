"""Tests for read-only cross-desk dependency overlay builder, applier, and Fact Graph integration."""

from graphlib import TopologicalSorter
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))
sys.path.insert(0, str(ROOT / "ops"))

from content import activate
from web.dep_overlay import (
    apply_dependency_overlay,
    build_dependency_overlay,
    build_dependency_overlay_from_sources,
    load_dependency_overlay,
    parse_lean_imports,
)
from web.graph import build_fact_graph_db, query_graph_summary, query_subgraph


class DependencyOverlayTests(unittest.TestCase):
    def test_parse_lean_imports_handles_nested_comments_and_modifiers(self):
        src = """
/-
  outer comment /- nested import Conjectures.Goldbach.FakeInComment -/
  still inside comment
  import Conjectures.Goldbach.AlsoFake
-/
-- import Conjectures.Goldbach.LineCommentFake
prelude
module
import Mathlib
public import Conjectures.Goldbach.First -- trailing comment
private import all Conjectures.TwinPrimes.Second
meta import «Conjectures.Goldbach.Third»

theorem foo : True := by
  -- import Conjectures.Goldbach.AfterHeader
  trivial
"""
        self.assertEqual(
            parse_lean_imports(src),
            [
                "Mathlib",
                "Conjectures.Goldbach.First",
                "Conjectures.TwinPrimes.Second",
                "Conjectures.Goldbach.Third",
            ],
        )

    def test_folder_helpers_cross_desk_cycles_change_sets_and_immutability(self):
        gaps_doc = {
            "tracks": [
                {"id": "t-base", "title": {"zh": "基础", "en": "Base"}, "description": {"zh": "a", "en": "a"}, "feeds": []},
                {"id": "t-top", "title": {"zh": "顶层", "en": "Top"}, "description": {"zh": "b", "en": "b"}, "feeds": []},
            ],
            "gaps": [
                {
                    "id": "L-goldbach-base",
                    "track": "t-base",
                    "module": "Conjectures.Goldbach.Base",
                    "file": "lean/Conjectures/Goldbach/Base.lean",
                    "statement": "1 = 1",
                    "imports": [],
                    "depends_on": [],
                },
                {
                    "id": "L-goldbach-top",
                    "track": "t-top",
                    "module": "Conjectures.Goldbach.Top",
                    "file": "lean/Conjectures/Goldbach/Top.lean",
                    "statement": "2 = 2",
                    "imports": ["Conjectures.Goldbach.Base"],
                    "depends_on": ["L-goldbach-base"],
                },
                {
                    "id": "L-goldbach-bridge",
                    "track": "t-top",
                    "module": "Conjectures.Goldbach.Bridge",
                    "file": "lean/Conjectures/Goldbach/Bridge.lean",
                    "statement": "3 = 3",
                    "imports": [],
                    "depends_on": [],
                },
            ],
        }
        problems_doc = {
            "twin-primes": {
                "gaps": [
                    {
                        "id": "L-twin-primes-helper",
                        "module": "Conjectures.TwinPrimes.Helper",
                        "file": "lean/Conjectures/TwinPrimes/Helper.lean",
                        "statement": "4 = 4",
                        "imports": [],
                        "depends_on": [],
                    }
                ]
            }
        }
        lean_files = {
            # Entry file imports its own folder helper and a dynamic cut module.
            "lean/Conjectures/Goldbach/Top.lean": (
                "import Conjectures.Goldbach.Top.Aux\n"
                "import Conjectures.Cuts.Task0123456789abcdef01234567\n"
                "theorem Conjectures.Goldbach.Top : 2 = 2 := rfl\n"
            ),
            # Folder helper imports cross-desk TwinPrimes.Helper and self sub-helper.
            "lean/Conjectures/Goldbach/Top/Aux.lean": (
                "import Conjectures.Goldbach.Top.SubAux\n"
                "import Conjectures.TwinPrimes.Helper\n"
                "def aux := 1\n"
            ),
            # Base attempts a reverse import of Top -> must be skipped to preserve acyclicity!
            "lean/Conjectures/Goldbach/Base.lean": (
                "import Conjectures.Goldbach.Top\n"
                "theorem Conjectures.Goldbach.Base : 1 = 1 := rfl\n"
            ),
        }
        change_sets = {
            "research/change-sets/sr-1.json": json.dumps({
                "version": 1,
                "request_id": "req-sr-1",
                "links": [
                    {
                        "kind": "sufficient_reduction",
                        "output": "L-goldbach-top",
                        "inputs": ["L-twin-primes-helper"],
                        "bridge": "L-goldbach-bridge",
                    },
                    # Duplicate reduction should be deduped.
                    {
                        "kind": "sufficient_reduction",
                        "output": "L-goldbach-top",
                        "inputs": ["L-twin-primes-helper"],
                        "bridge": "L-goldbach-bridge",
                    },
                ],
            }),
        }

        overlay = build_dependency_overlay_from_sources(
            gaps_doc, problems_doc, lean_files, change_sets, source_sha="a" * 40
        )
        self.assertEqual(overlay["stats"]["lean_files_scanned"], 3)
        self.assertEqual(overlay["stats"]["change_sets_scanned"], 1)
        self.assertEqual(overlay["stats"]["skipped_cycles"], 1)
        self.assertEqual(overlay["stats"]["static_reduction_count"], 1)

        # Folder helper cross-desk import attributed to L-goldbach-top, plus bridge from change-set.
        self.assertEqual(
            overlay["extra_depends_on"]["L-goldbach-top"],
            ["L-twin-primes-helper", "L-goldbach-bridge"],
        )
        # Reverse import cycle skipped cleanly.
        self.assertNotIn("L-goldbach-base", overlay["extra_depends_on"])
        self.assertEqual(
            overlay["cut_imports"]["L-goldbach-top"],
            ["Conjectures.Cuts.Task0123456789abcdef01234567"],
        )
        self.assertEqual(
            overlay["static_reductions"]["L-goldbach-top"],
            [{"inputs": ["L-twin-primes-helper"], "bridge": "L-goldbach-bridge", "request_id": "req-sr-1"}],
        )
        self.assertEqual(overlay["extra_track_feeds"], {"t-base": ["t-top"]})
        self.assertIn("Conjectures.Goldbach.Top.Aux", overlay["module_imports"])

        # Apply overlay and verify strict statement/imports/module/file immutability.
        orig_gaps_json = json.dumps(gaps_doc, sort_keys=True)
        orig_probs_json = json.dumps(problems_doc, sort_keys=True)
        eg, ep = apply_dependency_overlay(gaps_doc, problems_doc, overlay)
        self.assertEqual(json.dumps(gaps_doc, sort_keys=True), orig_gaps_json)
        self.assertEqual(json.dumps(problems_doc, sort_keys=True), orig_probs_json)

        by_id = {g["id"]: g for g in eg["gaps"]} | {g["id"]: g for d in ep.values() for g in d["gaps"]}
        self.assertEqual(
            by_id["L-goldbach-top"]["depends_on"],
            ["L-goldbach-base", "L-twin-primes-helper", "L-goldbach-bridge"],
        )
        self.assertEqual(by_id["L-goldbach-top"]["imports"], ["Conjectures.Goldbach.Base"])
        self.assertEqual(by_id["L-goldbach-top"]["statement"], "2 = 2")
        self.assertEqual(by_id["L-goldbach-top"]["file"], "lean/Conjectures/Goldbach/Top.lean")
        self.assertEqual(eg["tracks"][0]["feeds"], ["t-top"])

        # Combined dependency graph is strictly acyclic.
        ts = TopologicalSorter({gid: set(g.get("depends_on", ())) for gid, g in by_id.items()})
        self.assertEqual(len(tuple(ts.static_order())), 4)

        # Fact Graph receives both overlay depends_on and static_reduction edges.
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "fact-graph.sqlite"
            meta = build_fact_graph_db(db, gaps_doc, problems_doc, overlay=overlay)
            self.assertEqual(meta["static_reduction_edges"], "2")
            summary = query_graph_summary(db)
            self.assertEqual(summary["stats"]["static_reduction_edges"], 2)
            sub = query_subgraph(db, "L-goldbach-top", depth=1)
            edge_triples = {(e["src"], e["dst"], e["kind"]) for e in sub["edges"]}
            self.assertIn(("L-twin-primes-helper", "L-goldbach-top", "depends_on"), edge_triples)
            self.assertIn(("L-twin-primes-helper", "L-goldbach-top", "static_reduction"), edge_triples)
            self.assertIn(("L-goldbach-bridge", "L-goldbach-top", "static_reduction"), edge_triples)

    def test_git_build_activate_and_corrupt_overlay_graceful_degradation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db = root / "git"
            subprocess.run(["git", "init", "-q", db], check=True)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", db, "-c", "user.name=test", "-c", "user.email=test@example.org", *args],
                    text=True,
                ).strip()

            (db / "research/change-sets").mkdir(parents=True)
            (db / "lean/Conjectures/Goldbach").mkdir(parents=True)
            gaps_doc = {
                "tracks": [],
                "gaps": [
                    {
                        "id": "L-goldbach-p",
                        "module": "Conjectures.Goldbach.P",
                        "file": "lean/Conjectures/Goldbach/P.lean",
                        "statement": "True",
                        "imports": [],
                    },
                    {
                        "id": "L-goldbach-c",
                        "module": "Conjectures.Goldbach.C",
                        "file": "lean/Conjectures/Goldbach/C.lean",
                        "statement": "True",
                        "imports": [],
                    },
                    {
                        "id": "L-goldbach-b",
                        "module": "Conjectures.Goldbach.B",
                        "file": "lean/Conjectures/Goldbach/B.lean",
                        "statement": "True",
                        "imports": [],
                    },
                ],
            }
            (db / "research/gaps.json").write_text(json.dumps(gaps_doc), encoding="utf-8")
            (db / "research/problems.json").write_text("{}", encoding="utf-8")
            (db / "research/ROADMAP.md").write_text("Roadmap", encoding="utf-8")
            (db / "lean/Conjectures/Goldbach/P.lean").write_text(
                "import Conjectures.Goldbach.C\ntheorem Conjectures.Goldbach.P : True := trivial\n",
                encoding="utf-8",
            )
            (db / "research/change-sets/cs.json").write_text(
                json.dumps({
                    "version": 1,
                    "request_id": "req-git-1",
                    "links": [
                        {
                            "kind": "sufficient_reduction",
                            "output": "L-goldbach-p",
                            "inputs": ["L-goldbach-c"],
                            "bridge": "L-goldbach-b",
                        }
                    ],
                }),
                encoding="utf-8",
            )
            git("add", ".")
            git("commit", "-qm", "init")
            sha = git("rev-parse", "HEAD")

            direct_overlay = build_dependency_overlay(db, sha, gaps_doc, {})
            self.assertEqual(direct_overlay["source_sha"], sha)
            self.assertEqual(direct_overlay["extra_depends_on"]["L-goldbach-p"], ["L-goldbach-c", "L-goldbach-b"])

            activate(root, db, sha, {}, 4)
            snap = root / "current"
            loaded = load_dependency_overlay(snap)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["stats"]["static_reduction_count"], 1)
            summary = query_graph_summary(snap / "fact-graph.sqlite")
            self.assertEqual(summary["stats"]["static_reduction_edges"], 2)

            # Corrupt or wrong-version overlay degrades gracefully to None.
            bad_dir = root / "bad-snap"
            bad_dir.mkdir()
            self.assertIsNone(load_dependency_overlay(bad_dir))
            (bad_dir / "dependency-overlay.json").write_text("{not-json", encoding="utf-8")
            self.assertIsNone(load_dependency_overlay(bad_dir))
            (bad_dir / "dependency-overlay.json").write_text(json.dumps({"version": 99}), encoding="utf-8")
            self.assertIsNone(load_dependency_overlay(bad_dir))

    def test_extra_track_feeds_ignores_cross_desk_track_name_collisions_and_dedups_sr_inputs(self):
        gaps_doc = {
            "tracks": [
                {"id": "track-a", "title": {"zh": "A", "en": "A"}, "description": {"zh": "", "en": ""}, "feeds": []},
                {"id": "track-b", "title": {"zh": "B", "en": "B"}, "description": {"zh": "", "en": ""}, "feeds": []},
            ],
            "gaps": [
                {
                    "id": "L-goldbach-consumer",
                    "track": "track-b",
                    "module": "Conjectures.Goldbach.Consumer",
                    "file": "lean/Conjectures/Goldbach/Consumer.lean",
                    "depends_on": [],
                    "imports": [],
                },
                {
                    "id": "L-goldbach-in1",
                    "track": "track-b",
                    "module": "Conjectures.Goldbach.InOne",
                    "file": "lean/Conjectures/Goldbach/InOne.lean",
                    "depends_on": [],
                    "imports": [],
                },
                {
                    "id": "L-goldbach-br",
                    "track": "track-b",
                    "module": "Conjectures.Goldbach.Br",
                    "file": "lean/Conjectures/Goldbach/Br.lean",
                    "depends_on": [],
                    "imports": [],
                },
            ],
        }
        # Non-Goldbach task happens to share track ID "track-a" with Goldbach!
        problems_doc = {
            "twin-primes": {
                "gaps": [
                    {
                        "id": "L-twin-primes-shared-track",
                        "track": "track-a",
                        "module": "Conjectures.TwinPrimes.SharedTrack",
                        "file": "lean/Conjectures/TwinPrimes/SharedTrack.lean",
                        "depends_on": [],
                        "imports": [],
                    }
                ]
            }
        }
        lean_files = {
            "lean/Conjectures/Goldbach/Consumer.lean": "import Conjectures.TwinPrimes.SharedTrack\n",
        }
        change_sets = {
            "research/change-sets/dup.json": json.dumps({
                "version": 1,
                "request_id": "dup-sr",
                "links": [
                    {
                        "kind": "sufficient_reduction",
                        "output": "L-goldbach-consumer",
                        "inputs": ["L-goldbach-in1", "L-goldbach-in1"],
                        "bridge": "L-goldbach-br",
                    }
                ],
            }),
        }
        overlay = build_dependency_overlay_from_sources(gaps_doc, problems_doc, lean_files, change_sets)
        # Cross-desk dependency on twin-primes task with track="track-a" must NOT add track-a -> track-b feed.
        self.assertEqual(overlay["extra_track_feeds"], {})
        # Duplicate inputs in sufficient_reduction are deduplicated cleanly.
        self.assertEqual(
            overlay["static_reductions"]["L-goldbach-consumer"][0]["inputs"],
            ["L-goldbach-in1"],
        )


if __name__ == "__main__":
    unittest.main()
