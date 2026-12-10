"""Explicit maintenance access to a held three-DB workspace or an unbound legacy site."""
from contextlib import closing, contextmanager, nullcontext, redirect_stdout
import io
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
ENVIRONMENTS = ("local", "staging", "production")


def managed(state):
    return any(os.path.lexists(state / f"phase1-{env}-{name}")
               for env in ENVIRONMENTS for name in ("origin.json", "writer.json", "operator.lock"))


def legacy_path(path):
    """An explicit old filename must not bypass an existing binding."""
    path = Path(path).absolute()
    if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
        raise ValueError("拒绝指向链接的旧库")
    resolved = path.resolve()
    for parent in (path.parent, resolved.parent):
        markers = ("workspace.json", "report.json", "approval.json", "goldbach.sqlite3", "activity.sqlite3")
        if (managed(parent) or any(os.path.lexists(parent / filename) for filename in markers)
                or (parent.name == "control-plane" and managed(parent.parent))):
            raise ValueError("目录已受三库工具管理，拒绝访问旧库。请指定 --state-dir 和 --environment")
    if resolved.name in ("goldbach.sqlite3", "activity.sqlite3", "fact-graph.sqlite"):
        raise ValueError("不能将三库文件直接用作 --db")
    return resolved


def options(parser, *, desk=True):
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--state-dir", type=Path, help="网站持久状态目录，默认读取 STATE_DIRECTORY")
    if desk:
        group.add_argument("--db", type=Path, help="仅用于未绑定的旧版研究桌数据库")
        parser.add_argument("--desk", help="三库研究桌 slug")
    parser.add_argument("--environment", choices=ENVIRONMENTS, help="显式启用三库模式")


def state_dir(args, parser):
    chosen = args.state_dir or os.getenv("STATE_DIRECTORY")
    if not chosen:
        parser.error("请指定 --state-dir 或 STATE_DIRECTORY")
    state = Path(chosen).resolve(strict=True)
    if not state.is_dir():
        parser.error("状态目录不存在")
    return state


def _writer():
    # Stand-alone CLI entry points are also run directly from deploy/.
    for p in (ROOT, ROOT / "deploy"):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    from ops import phase1_writer
    return phase1_writer


@contextmanager
def workspace(state, env, *, write):
    if env not in ENVIRONMENTS:
        raise ValueError("缺少有效的三库环境")
    writer = _writer()
    if write:
        # Don't report success until candidate verification and publication finish.
        receipt = io.StringIO()
        with redirect_stdout(receipt), writer.offline_update(state, env) as root:
            yield root
        sys.stdout.write(receipt.getvalue())
        return
    path = writer.writer_path(state, env)
    doc = writer.read_binding(path, env)
    root = writer.working_root(state, doc)
    identity = writer.file_identity(root, doc)
    if doc.get("data_ids") is not None and doc["data_ids"] != writer.data_ids(root):
        raise ValueError("三库工作集与绑定记录不符")
    if not doc["enabled"]:
        writer.verify_hold(root, doc)
    for name, digest in doc["hashes"].items():
        if name.startswith("catalogue/") or name == "work/workspace.json":
            if writer.digest(root / name) != digest:
                raise ValueError("批准的题库或工作集描述已更改")
    yield root
    if writer.read_binding(path, env) != doc or writer.file_identity(root, doc) != identity:
        raise ValueError("三库绑定在查询期间已切换，请重新查询")


@contextmanager
def connection(args, parser, legacy, *, desk=True):
    """Scope desk SQL before it reaches SQLite. Moderation intentionally spans desks."""
    if not args.environment:
        if desk and args.desk:
            parser.error("--desk 需搭配 --environment")
        if desk:
            path = args.db or state_dir(args, parser) / "verdicts.sqlite3"
            target = legacy_path(path)
        else:
            target = state_dir(args, parser)
            legacy_path(target / "actor-moderation.sqlite3")
        with closing(legacy(target)) as conn:
            yield conn
        return
    if desk and (args.db or not args.desk):
        parser.error("三库模式必须指定 --desk，不允许 --db")
    state = state_dir(args, parser)
    with workspace(state, args.environment, write=not args.list) as root:
        from deploy.web.desk.three_db_lifecycle import Lifecycle
        from deploy.web.desk.three_db import transaction
        service = Lifecycle(root / "work")
        if desk:
            with transaction(service, args.desk, write=not args.list) as conn:
                yield conn
        else:
            mode = "ro" if args.list else "rw"
            with closing(sqlite3.connect(service.core_path.as_uri() + "?mode=" + mode,
                                         uri=True, timeout=15)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN" if args.list else "BEGIN IMMEDIATE")
                yield db


def mutation(conn):
    # Scoped connections are already inside the workspace transaction.
    return nullcontext() if hasattr(conn, "desk_slug") else conn


def assigned_id(conn, cursor, table):
    if not hasattr(conn, "desk_slug"):
        return cursor.lastrowid
    if table not in ("point_adjustments", "additional_proofs"):
        raise ValueError("Unknown adjustment table")
    # IDs are monotonically allocated by desk_sequences under BEGIN IMMEDIATE.
    return conn.execute(f"SELECT max(id) FROM {table}").fetchone()[0]
