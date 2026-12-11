"""Stop legacy startup before it creates or migrates files in a three-DB batch."""
from pathlib import Path
import sqlite3


def connect_service(path, *, timeout=10):
    """Open a shared service DB without recreating missing managed files."""
    file = Path(path)
    if file.name not in ('goldbach.sqlite3', 'activity.sqlite3'):
        return sqlite3.connect(path, timeout=timeout)
    directory = file.parent
    if (directory / 'report.json').is_file() and not (directory / 'workspace.json').exists():
        # Audits use the same reporting queries against a frozen, self-contained batch.
        return sqlite3.connect(file.absolute().as_uri() + '?mode=ro&immutable=1', uri=True, timeout=timeout)
    if (not (directory / 'workspace.json').is_file() or (directory / 'report.json').exists()
            or file.is_symlink() or file.stat().st_nlink != 1):
        raise ValueError('需要已验证的三库工作副本')
    from . import core_postgres
    pg = core_postgres.connect(file, implicit=True, timeout=timeout)
    if pg is not None:
        return pg
    db = sqlite3.connect(file.absolute().as_uri() + '?mode=rw', uri=True, timeout=timeout)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA synchronous=FULL')
        return db
    except Exception:
        db.close()
        raise


def reject_three_db_target(db_path):
    path = Path(db_path).absolute()
    for parent in {path.parent.resolve(), path.resolve().parent}:
        # Check the parent as well for control-plane/platform.sqlite3.
        for root in (parent, parent.parent) if parent.name == 'control-plane' else (parent,):
            if ((root / 'goldbach.sqlite3').exists() or (root / 'activity.sqlite3').exists()) and (
                    (root / 'report.json').exists() or (root / 'workspace.json').exists()):
                raise ValueError('旧服务禁止初始化三库目录，请在独立工作副本使用三库入口')
