"""Reviewed source DDL for the offline migration. Never run service initializers on a backup."""

from contextlib import closing
from functools import lru_cache
from pathlib import Path
import re
import sqlite3


# File stems, not inferred from user-controlled sqlite_schema or from the current task desk.
DESKS = (
    "verdicts", "erdos", "hash-collision-lab", "joshi-abc", "legendre", "log-rank",
    "neg-moments", "no-three-in-line", "odd-perfect", "quadratic-primes",
    "sieve-parity", "square-packing", "twin-primes",
)
SOURCES = DESKS + (
    "platform", "actor-moderation", "github-device", "contributor-links",
    "task-display", "page-views", "link-clicks", "fact-graph",
)


CLICK_TARGETS = frozenset({"link_click_targets", "link_click_targets_daily"})
SHARED_STORES = frozenset({"actor-moderation", "github-device", "contributor-links",
                           "task-display", "page-views", "link-clicks"})


def has_click_targets(tables):
    """Older snapshots have neither table; a partial upgrade is never accepted."""
    present = CLICK_TARGETS.intersection(tables)
    if present and present != CLICK_TARGETS:
        raise ValueError(f"link-clicks 目标点击表缺失 {sorted(CLICK_TARGETS - present)}")
    return bool(present)


@lru_cache(maxsize=1)
def _sections():
    sql = Path(__file__).with_name("source_schemas.sql").read_text(encoding="utf-8")
    parts = re.split(r"^-- \[([a-z_-]+)\]$", sql, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def _history(name):
    if name in ("neg-moments", "sieve-parity"):
        return []
    if name in ("erdos", "legendre", "odd-perfect"):
        return ["dynamic"]
    return ["dynamic", "baseline"]


def create_empty(conn, name, *, include_recovery=False, include_click_targets=False):
    """Create a schema-only fixture matching the 2026-12-08 source or its dev upgrade."""
    if name not in SOURCES:
        raise ValueError(f"未知源库 {name}")
    if name not in DESKS:
        conn.executescript(_sections()[name])
        if name == "link-clicks" and include_click_targets:
            conn.executescript(_sections()["click-targets"])
        return
    sections = ["desk", *_history(name)]
    if name != "hash-collision-lab":
        sections.append("accepted_lemma")
    if include_recovery:
        sections.append("recovery")
    conn.executescript("\n".join(_sections()[section] for section in sections))


# Compare the reviewed statements token by token. Keep string literals (including case
# and whitespace) intact, in particular defaults, CHECK values and partial predicates.
_TOKEN = re.compile(r"""'(?:''|[^'])*'|"(?:""|[^"])*"|--[^\n]*|/\*.*?\*/|\w+|\S""", re.S)


def _signature(kind, sql):
    tokens = tuple(
        word if word.startswith(("'", '"')) else word.upper()
        for word in _TOKEN.findall(sql)
        if not word.startswith(("--", "/*"))
    )
    # The graph is copied byte-for-byte. Its reader unpacks SELECT * by position.
    if kind != "table" or tokens[2:3] in (("NODES",), ("EDGES",), ("META",)):
        return tokens
    # ALTER TABLE and a fresh dev initialization can yield different field orders.
    # Split at *outer* commas only. E.g. PRIMARY KEY(a,b) != PRIMARY KEY(b,a).
    if tokens[:2] != ("CREATE", "TABLE") or tokens[3:4] != ("(",):
        raise ValueError("不支持的建表语句")
    definitions = []
    depth = 0
    start = 4
    for i in range(start, len(tokens)):
        token = tokens[i]
        if not depth and token in (",", ")"):
            definitions.append(tokens[start:i])
            start = i + 1
            if token == ")":
                return tokens[:4], tuple(sorted(definitions)), tokens[i:]
        elif token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
    raise ValueError("建表语句未闭合")


def _catalog(conn):
    result = {}
    # Implicit autoindexes (SQL NULL) follow from the checked UNIQUE/PK clauses.
    for kind, name, owner, sql in conn.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_schema WHERE sql IS NOT NULL"
    ):
        if kind == "table" and name in ("sqlite_stat1", "sqlite_stat4"):
            continue  # SQLite ANALYZE statistics are not business objects.
        key = (kind, name)
        if key in result:
            raise ValueError(f"重复结构对象 {kind} {name}")
        result[key] = (owner, _signature(kind, sql))
    return result


@lru_cache(maxsize=None)
def _expected(sections):
    with closing(sqlite3.connect(":memory:")) as db:
        for section in sections:
            db.executescript(_sections()[section])
        return _catalog(db)


@lru_cache(maxsize=1)
def _empty_desk_catalog():
    # The auxiliary files found on 2026-12-10 contain the entire desk schema
    # except verdicts and its indexes. Match declarations, not just table names.
    return {key: entry for key, entry in _expected(("desk", "recovery")).items()
            if entry[0] != "verdicts"}


def _check_empty_desk(conn, name, business):
    extra = sorted(t for kind, t in _empty_desk_catalog() if kind == "table" and t != "sqlite_sequence")
    for table in extra:
        if conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
            raise ValueError(f"{name}.{table} 附带研究桌表非空，无法确定归属")
    for table, in conn.execute("SELECT name FROM sqlite_sequence"):
        if ("table", table) not in business:
            raise ValueError(f"{name} 附带研究桌表或未知表含序列记录")
    return extra


def validate_empty_control_plane(conn):
    if _catalog(conn) != _empty_desk_catalog():
        raise ValueError("control_plane.sqlite3 占位库结构不符")
    _check_empty_desk(conn, "control_plane.sqlite3", {})
    if (conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or conn.execute("PRAGMA foreign_key_check").fetchone()):
        raise ValueError("control_plane.sqlite3 占位库完整性异常")


def validate_history(records):
    """A freshly initialized desk must not silently replace a historical one."""
    existing = {name for name in DESKS if "dynamic_tasks" in records[name]["tables"]}
    expected = {name for name in DESKS if _history(name)}
    if existing != expected and (existing or any(records[n]["missing_recovery"] for n in DESKS)):
        raise ValueError("历史表清单与备份不符，禁止混用新建桌和历史桌")


def validate(conn, name):
    """Validate all objects and return only the proven-empty incidental desk tables."""
    if name not in SOURCES:
        raise ValueError(f"未知源库 {name}")
    actual = _catalog(conn)
    sections = [name]
    if name == "link-clicks" and has_click_targets(t for kind, t in actual if kind == "table"):
        sections.append("click-targets")
    if name in DESKS:
        sections = ["desk"]
        # Existing desks keep their exact historical inventory. Fresh dev creates
        # recovery challenges and none of the four retired tables. A partial loss
        # (e.g. just the replay table) must not be mistaken for a version upgrade.
        recovery = ("table", "consumed_recover_challenges") in actual
        historical = ("dynamic_routes", "dynamic_tasks", "dynamic_task_audit",
                      "goldbach_baseline_replays")
        fresh = recovery and not any(("table", t) in actual for t in historical)
        if not fresh:
            sections.extend(_history(name))
        if recovery:
            sections.append("recovery")
        # One old desk lacks this non-unique lookup index. Its verdicts table and
        # accepted_proved_lemma are still mandatory, even if they contain no rows.
        if fresh or name != "hash-collision-lab" or ("index", "accepted_lemma") in actual:
            sections.append("accepted_lemma")
    business = _expected(tuple(sections))
    incidental = name in SHARED_STORES and ("table", "goldbach_leases") in actual
    expected = {**business, **_empty_desk_catalog()} if incidental else business
    missing = sorted(expected.keys() - actual.keys())
    extra = sorted(actual.keys() - expected.keys())
    changed = sorted(key for key in actual.keys() & expected.keys() if actual[key] != expected[key])
    if missing or extra or changed:
        raise ValueError(
            f"{name} 源库结构不符，缺少 {missing}，多出 {extra}，定义不同 {changed}"
        )
    return _check_empty_desk(conn, name, business) if incidental else []
