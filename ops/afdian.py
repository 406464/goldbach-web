#!/usr/bin/env python3
"""Reconcile Afdian donations into the Goldbach web database, or print the stored totals."""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from deploy import donations  # noqa: E402


def database(explicit):
    if explicit:
        return explicit
    state = os.environ.get("STATE_DIRECTORY")
    return str(Path(state) / "contributor-links.sqlite3") if state else str(ROOT / ".local" / "state" / "contributor-links.sqlite3")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sync", "status"))
    parser.add_argument("--db", default=None, help="path to contributor-links.sqlite3 (default: $STATE_DIRECTORY)")
    args = parser.parse_args(argv)
    path = database(args.db)
    if any(Path(path).resolve().parent.glob("phase1-*-origin.json")):
        parser.error("已绑定三库，请使用站内捐赠同步，禁止访问旧库")
    if args.action == "status":
        try:
            print(json.dumps(donations.sync_state(path), ensure_ascii=False, sort_keys=True))
        except (sqlite3.Error, OSError) as error:
            print(f"donations status unavailable: {type(error).__name__}", file=sys.stderr)
            return 1
        return 0
    user_id = os.environ.get("AFDIAN_USER_ID", "").strip()
    token = os.environ.get("AFDIAN_TOKEN", "").strip()
    if not user_id or not token:
        print("AFDIAN_USER_ID and AFDIAN_TOKEN are required", file=sys.stderr)
        return 2
    try:
        print(json.dumps(donations.sync(path, user_id, token), ensure_ascii=False, sort_keys=True))
    except Exception as error:  # credentials and payloads must never reach the log
        print(f"afdian sync failed: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
