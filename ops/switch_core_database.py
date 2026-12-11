#!/usr/bin/env python3
"""Switch the held staging Goldbach core. Use the site gate separately to reopen and verify HTTP."""
import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "deploy")]

from ops import phase1_recovery, phase1_writer
from ops.postgres_core import workspace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--environment", required=True, choices=["staging","local"])
    parser.add_argument("--to", required=True, choices=["sqlite","postgresql","resume-current-postgresql"])
    args = parser.parse_args()
    state = args.state_dir.resolve(strict=True)
    started = time.monotonic()
    with phase1_writer.maintenance(state,args.environment) as (root, doc):
        if not phase1_writer.manual_hold_path(state,args.environment).is_file():
            raise ValueError("Explicit maintenance hold required")
        prev = workspace.core_postgres.binding(root / "work/goldbach.sqlite3")
        if args.to == "resume-current-postgresql":
            if not prev:
                raise ValueError("Current batch is not a PostgreSQL batch")
            schema, generation = doc["held_hashes"]["postgres"].split(":")
            if prev[0] != schema:
                raise ValueError("Retirement receipt mismatch")
            workspace.set_writable(schema,int(generation),True)
        else:
            current = "postgresql" if prev else "sqlite"
            if args.to == current:
                raise ValueError(f"Current batch already uses {current}")
            with phase1_recovery.candidate(state, root, doc, backend=args.to):
                pass
    print(json.dumps(dict(core=args.to, held=True, elapsed_seconds=round(time.monotonic()-started,3))))


if __name__ == "__main__":
    main()
