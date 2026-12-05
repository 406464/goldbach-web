"""Read-only cross-desk dependency overlay builder and applier for Goldbach web snapshots.

Computes ground-truth Lean import dependencies (including folder-submission helper
modules under ``lean/Conjectures/<Desk>/<Entry>/``), change-set links / static
``sufficient_reduction`` records, and acyclic Goldbach track feed projections
directly from a read-only Git mirror without mutating upstream ``gaps.json`` or
``problems.json`` (preserving 100% compatibility with CI and CLI hash checks).
"""

from graphlib import TopologicalSorter
import json
import os
from pathlib import Path
import re
import subprocess
from threading import Thread

OVERLAY_VERSION = 1
MAX_BLOB_BYTES = 32 * 1024 * 1024

COMMUNITY_PROOF = re.compile(r"Conjectures\.[A-Z][A-Za-z0-9]*\.[A-Z][A-Za-z0-9]*")
CUT_MODULE = re.compile(r"Conjectures\.Cuts\.(?:Task|Cut|Refute)[0-9a-f]{24}")
HEADER_IMPORT = re.compile(r"^\s*(?:(?:public|meta|private)\s+)*import\s+(?:all\s+)?([A-Za-z0-9_.'«»]+)")


def empty_overlay(source_sha=None):
    return {
        "version": OVERLAY_VERSION,
        "source_sha": source_sha,
        "extra_depends_on": {},
        "static_reductions": {},
        "cut_imports": {},
        "module_imports": {},
        "extra_track_feeds": {},
        "stats": {
            "lean_files_scanned": 0,
            "change_sets_scanned": 0,
            "added_edges": 0,
            "skipped_cycles": 0,
            "static_reduction_count": 0,
        },
    }


def _reaches(start, target, graph):
    if start == target:
        return True
    stack = [start]
    visited = {start}
    while stack:
        node = stack.pop()
        for nxt in graph.get(node, ()):
            if nxt == target:
                return True
            if nxt not in visited:
                visited.add(nxt)
                stack.append(nxt)
    return False


def parse_lean_imports(text):
    """Extract module names imported in a Lean file header, skipping nested block and line comments."""
    imports = []
    in_block = 0
    for raw_line in text.splitlines():
        line = []
        i = 0
        n = len(raw_line)
        while i < n:
            if in_block > 0:
                if raw_line.startswith("/-", i):
                    in_block += 1
                    i += 2
                elif raw_line.startswith("-/", i):
                    in_block -= 1
                    i += 2
                else:
                    i += 1
            else:
                if raw_line.startswith("--", i):
                    break
                if raw_line.startswith("/-", i):
                    in_block += 1
                    i += 2
                else:
                    line.append(raw_line[i])
                    i += 1
        cleaned = "".join(line).strip()
        if not cleaned or cleaned in {"prelude", "module"}:
            continue
        match = HEADER_IMPORT.match(cleaned)
        if not match:
            break
        imports.append(match.group(1).replace("«", "").replace("»", ""))
    return imports


def _resolve_module_owner(module_name, by_module):
    """Map a Lean module (or a folder-submission helper under Entry/*) to its owning gap ID."""
    if not module_name:
        return None
    owner = by_module.get(module_name)
    if owner is not None:
        return owner
    parts = module_name.split(".")
    # Auxiliary modules live under Conjectures.<Desk>.<Entry>.<Helper...>.
    for end in range(len(parts) - 1, 2, -1):
        candidate = ".".join(parts[:end])
        owner = by_module.get(candidate)
        if owner is not None:
            return owner
    return None


def _iter_desks(gaps_doc, problems_doc):
    if isinstance(gaps_doc, dict):
        yield "goldbach", gaps_doc
    if isinstance(problems_doc, dict):
        for slug, desk in problems_doc.items():
            if isinstance(slug, str) and isinstance(desk, dict):
                yield slug, desk


def _sync_extra_track_feeds(gaps_doc, extra_depends_on):
    """Compute acyclic extra track feed edges for Goldbach tracks induced by task dependencies."""
    tracks = gaps_doc.get("tracks") if isinstance(gaps_doc, dict) else None
    if not isinstance(tracks, list) or not tracks:
        return {}
    tracks_by_id = {
        r["id"]: r for r in tracks
        if isinstance(r, dict) and isinstance(r.get("id"), str)
    }
    if not tracks_by_id:
        return {}
    goldbach_by_id = {
        g["id"]: g for g in (gaps_doc.get("gaps") or ())
        if isinstance(g, dict) and isinstance(g.get("id"), str)
    }
    feed_adj = {
        tid: {u for u in (r.get("feeds") or ()) if u in tracks_by_id}
        for tid, r in tracks_by_id.items()
    }
    try:
        tuple(TopologicalSorter({
            u: {t for t, outs in feed_adj.items() if u in outs}
            for u in tracks_by_id
        }).static_order())
    except ValueError:
        return {}

    extra_feeds = {}
    for gap in gaps_doc.get("gaps") or ():
        if not isinstance(gap, dict):
            continue
        gid = gap.get("id")
        consumer_track = gap.get("track")
        if not isinstance(gid, str) or consumer_track not in tracks_by_id:
            continue
        all_deps = [*(gap.get("depends_on") or ()), *extra_depends_on.get(gid, ())]
        for dep_id in all_deps:
            dep = goldbach_by_id.get(dep_id)
            if not dep:
                continue
            provider_track = dep.get("track")
            if (
                not provider_track
                or provider_track == consumer_track
                or provider_track not in tracks_by_id
            ):
                continue
            if consumer_track in feed_adj[provider_track]:
                continue
            if not _reaches(consumer_track, provider_track, feed_adj):
                feed_adj[provider_track].add(consumer_track)
                extra_feeds.setdefault(provider_track, []).append(consumer_track)
    return extra_feeds


def build_dependency_overlay_from_sources(
    gaps_doc,
    problems_doc,
    lean_files,
    change_sets,
    *,
    source_sha=None,
):
    """Build a read-only dependency overlay dict from in-memory Lean files and change-sets."""
    by_id = {}
    by_module = {}
    for _, doc in _iter_desks(gaps_doc, problems_doc):
        for gap in doc.get("gaps") or ():
            if not isinstance(gap, dict):
                continue
            gid = gap.get("id")
            if not isinstance(gid, str) or not gid.strip():
                continue
            by_id[gid] = gap
            module = gap.get("module")
            if isinstance(module, str) and COMMUNITY_PROOF.fullmatch(module):
                by_module[module] = gid

    adj = {}
    for gid, gap in by_id.items():
        adj[gid] = {
            dep for dep in (gap.get("depends_on") or ())
            if isinstance(dep, str) and dep in by_id and dep != gid
        }

    extra_depends_on = {}
    static_reductions = {}
    static_reduction_sigs = {}
    cut_imports = {}
    module_imports = {}
    added_edges = 0
    skipped_cycles = 0

    # Layer 2: ground-truth Lean proof imports (including folder-submission auxiliary helpers).
    lean_scanned = 0
    for path in sorted(lean_files):
        if not path.startswith("lean/") or not path.endswith(".lean"):
            continue
        raw = lean_files[path]
        lean_scanned += 1
        mod_name = path[5:-5].replace("/", ".")
        if isinstance(raw, (list, tuple)):
            imports = list(raw)
        else:
            text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
            imports = parse_lean_imports(text)
        if not imports:
            continue
        conjecture_imports = [imp for imp in imports if imp.startswith("Conjectures.")]
        if conjecture_imports:
            module_imports[mod_name] = list(dict.fromkeys(conjecture_imports))

        owner_id = _resolve_module_owner(mod_name, by_module)
        if owner_id is None:
            continue
        for imp in imports:
            if CUT_MODULE.fullmatch(imp):
                bucket = cut_imports.setdefault(owner_id, [])
                if imp not in bucket:
                    bucket.append(imp)
                continue
            dep_id = _resolve_module_owner(imp, by_module)
            if not dep_id or dep_id == owner_id:
                continue
            if dep_id in adj[owner_id]:
                continue
            if _reaches(dep_id, owner_id, adj):
                skipped_cycles += 1
                continue
            adj[owner_id].add(dep_id)
            extra_depends_on.setdefault(owner_id, []).append(dep_id)
            added_edges += 1

    # Layer 3: change-sets (version == 1) links and formal sufficient_reduction records.
    cs_scanned = 0
    for path in sorted(change_sets):
        raw = change_sets[path]
        try:
            text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
            data = json.loads(text)
        except ValueError:
            continue
        if not isinstance(data, dict) or data.get("version") != 1:
            continue
        cs_scanned += 1
        req_id = data.get("request_id") or Path(path).stem
        links = data.get("links")
        if not isinstance(links, list):
            continue
        for link in links:
            if not isinstance(link, dict):
                continue
            output = link.get("output")
            if not isinstance(output, str) or output not in by_id:
                continue
            raw_inputs = link.get("inputs")
            if not isinstance(raw_inputs, list):
                raw_inputs = []
            all_inputs_valid = bool(raw_inputs) and all(
                isinstance(inp, str) and inp in by_id and inp != output
                for inp in raw_inputs
            )
            valid_inputs = list(dict.fromkeys(
                inp for inp in raw_inputs
                if isinstance(inp, str) and inp in by_id and inp != output
            ))
            bridge = link.get("bridge")
            has_valid_bridge = bool(isinstance(bridge, str) and bridge in by_id and bridge != output)
            candidates = list(dict.fromkeys([*valid_inputs, *([bridge] if has_valid_bridge else [])]))
            accepted_all = True
            for dep in candidates:
                if dep in adj[output]:
                    continue
                if _reaches(dep, output, adj):
                    accepted_all = False
                    skipped_cycles += 1
                    continue
                adj[output].add(dep)
                extra_depends_on.setdefault(output, []).append(dep)
                added_edges += 1
            if (
                link.get("kind") == "sufficient_reduction"
                and has_valid_bridge
                and all_inputs_valid
                and valid_inputs
                and accepted_all
            ):
                sig = (tuple(valid_inputs), bridge)
                seen_sigs = static_reduction_sigs.setdefault(output, set())
                if sig not in seen_sigs:
                    seen_sigs.add(sig)
                    static_reductions.setdefault(output, []).append({
                        "inputs": valid_inputs,
                        "bridge": bridge,
                        "request_id": req_id,
                    })

    # Layer 4: acyclic Goldbach track feed projections.
    extra_track_feeds = _sync_extra_track_feeds(gaps_doc, extra_depends_on)
    static_reduction_count = sum(len(items) for items in static_reductions.values())

    return {
        "version": OVERLAY_VERSION,
        "source_sha": source_sha,
        "extra_depends_on": extra_depends_on,
        "static_reductions": static_reductions,
        "cut_imports": cut_imports,
        "module_imports": module_imports,
        "extra_track_feeds": extra_track_feeds,
        "stats": {
            "lean_files_scanned": lean_scanned,
            "change_sets_scanned": cs_scanned,
            "added_edges": added_edges,
            "skipped_cycles": skipped_cycles,
            "static_reduction_count": static_reduction_count,
        },
    }


def _git_read_tree_blobs(git_dir, commit_sha):
    """Read lean/Conjectures/**/*.lean and research/change-sets/*.json in one batch pipe."""
    raw_tree = subprocess.check_output(
        [
            "git",
            "--no-replace-objects",
            "--git-dir",
            str(git_dir),
            "ls-tree",
            "-r",
            "-z",
            commit_sha,
            "--",
            "lean/Conjectures",
            "research/change-sets",
        ],
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    entries = []
    for entry in raw_tree.split(b"\0"):
        if not entry:
            continue
        header, name_bytes = entry.split(b"\t", 1)
        if not header.startswith(b"100"):
            continue
        path = os.fsdecode(name_bytes)
        if (path.startswith("lean/Conjectures/") and path.endswith(".lean")) or (
            path.startswith("research/change-sets/") and path.endswith(".json")
        ):
            oid = header.split()[2]
            entries.append((path, oid))

    lean_files = {}
    change_sets = {}
    if not entries:
        return lean_files, change_sets

    with subprocess.Popen(
        ["git", "--no-replace-objects", "--git-dir", str(git_dir), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        feed_error = []

        def _feed():
            try:
                proc.stdin.write(b"".join(oid + b"\n" for _, oid in entries))
                proc.stdin.flush()
            except OSError as exc:
                feed_error.append(exc)
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        feeder = Thread(target=_feed, daemon=True)
        feeder.start()
        try:
            for path, _ in entries:
                header_line = proc.stdout.readline()
                if not header_line:
                    raise ValueError("Unexpected EOF from git cat-file --batch")
                parts = header_line.split()
                if len(parts) < 3 or parts[1] != b"blob":
                    continue
                size = int(parts[2])
                content = proc.stdout.read(size)
                if len(content) != size or proc.stdout.read(1) != b"\n":
                    raise ValueError(f"Incomplete Git blob for {path}")
                if size > MAX_BLOB_BYTES:
                    continue
                if path.endswith(".lean"):
                    lean_files[path] = parse_lean_imports(content.decode("utf-8", errors="replace"))
                else:
                    change_sets[path] = content
        finally:
            feeder.join(timeout=5)
            if proc.stdout and not proc.stdout.closed:
                proc.stdout.close()
        if feed_error:
            raise feed_error[0]
    return lean_files, change_sets


def _resolve_git_dir(repo_path):
    path = Path(repo_path)
    if (path / "HEAD").is_file() and (path / "objects").is_dir():
        return path
    dot_git = path / ".git"
    if dot_git.is_dir():
        return dot_git
    return path


def build_dependency_overlay(git_dir, ref, gaps_doc, problems_doc):
    """Build a dependency overlay from a bare or working-tree Git mirror at ``ref``."""
    resolved_dir = _resolve_git_dir(git_dir)
    commit_sha = subprocess.check_output(
        [
            "git",
            "--no-replace-objects",
            "--git-dir",
            str(resolved_dir),
            "rev-parse",
            "--verify",
            f"{ref}^{{commit}}",
        ],
        stderr=subprocess.DEVNULL,
        timeout=30,
    ).decode("ascii").strip()
    lean_files, change_sets = _git_read_tree_blobs(resolved_dir, commit_sha)
    return build_dependency_overlay_from_sources(
        gaps_doc,
        problems_doc,
        lean_files,
        change_sets,
        source_sha=commit_sha,
    )


def load_dependency_overlay(snapshot_dir):
    """Load dependency-overlay.json from a snapshot directory, returning None if absent or invalid."""
    path = Path(snapshot_dir) / "dependency-overlay.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != OVERLAY_VERSION:
        return None
    return data


def _overlay_gap(gap, extra_deps_map, static_reds_map, cut_imports_map):
    if not isinstance(gap, dict):
        return gap
    gid = gap.get("id")
    if not isinstance(gid, str):
        return gap
    extra_deps = extra_deps_map.get(gid)
    extra_reds = static_reds_map.get(gid)
    extra_cuts = cut_imports_map.get(gid)
    if not extra_deps and not extra_reds and not extra_cuts:
        return gap
    updated = dict(gap)
    if extra_deps:
        merged_deps = list(dict.fromkeys([
            *(d for d in (gap.get("depends_on") or ()) if isinstance(d, str)),
            *(d for d in extra_deps if isinstance(d, str) and d != gid),
        ]))
        if merged_deps:
            updated["depends_on"] = merged_deps
    if extra_reds:
        existing = list(gap.get("static_reductions") or ())
        seen = {
            (tuple(r.get("inputs") or ()), r.get("bridge"))
            for r in existing
            if isinstance(r, dict)
        }
        for sr in extra_reds:
            if not isinstance(sr, dict):
                continue
            sig = (tuple(sr.get("inputs") or ()), sr.get("bridge"))
            if sig not in seen:
                seen.add(sig)
                existing.append(dict(sr))
        if existing:
            updated["static_reductions"] = existing
    if extra_cuts:
        merged_cuts = list(dict.fromkeys([
            *(c for c in (gap.get("cut_imports") or ()) if isinstance(c, str)),
            *(c for c in extra_cuts if isinstance(c, str)),
        ]))
        if merged_cuts:
            updated["cut_imports"] = merged_cuts
    return updated


def apply_dependency_overlay(goldbach_doc, problems_doc, overlay):
    """Return read-only enriched copies of (goldbach_doc, problems_doc) without altering statements or imports."""
    if not isinstance(overlay, dict) or overlay.get("version") != OVERLAY_VERSION:
        return goldbach_doc, problems_doc
    extra_deps_map = overlay.get("extra_depends_on") or {}
    static_reds_map = overlay.get("static_reductions") or {}
    cut_imports_map = overlay.get("cut_imports") or {}
    extra_feeds_map = overlay.get("extra_track_feeds") or {}

    enriched_goldbach = goldbach_doc
    if isinstance(goldbach_doc, dict):
        enriched_goldbach = dict(goldbach_doc)
        if isinstance(goldbach_doc.get("gaps"), list):
            enriched_goldbach["gaps"] = [
                _overlay_gap(g, extra_deps_map, static_reds_map, cut_imports_map)
                for g in goldbach_doc["gaps"]
            ]
        if isinstance(goldbach_doc.get("tracks"), list) and extra_feeds_map:
            new_tracks = []
            for track in goldbach_doc["tracks"]:
                if isinstance(track, dict) and track.get("id") in extra_feeds_map:
                    tcopy = dict(track)
                    tcopy["feeds"] = list(dict.fromkeys([
                        *(tcopy.get("feeds") or ()),
                        *extra_feeds_map[track["id"]],
                    ]))
                    new_tracks.append(tcopy)
                else:
                    new_tracks.append(track)
            enriched_goldbach["tracks"] = new_tracks

    enriched_problems = problems_doc
    if isinstance(problems_doc, dict):
        enriched_problems = {}
        for slug, desk in problems_doc.items():
            if isinstance(desk, dict) and isinstance(desk.get("gaps"), list):
                dcopy = dict(desk)
                dcopy["gaps"] = [
                    _overlay_gap(g, extra_deps_map, static_reds_map, cut_imports_map)
                    for g in desk["gaps"]
                ]
                enriched_problems[slug] = dcopy
            else:
                enriched_problems[slug] = desk

    return enriched_goldbach, enriched_problems
