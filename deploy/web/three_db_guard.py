"""Stop legacy startup before it creates or migrates files in a three-DB batch."""
from pathlib import Path


def reject_three_db_target(db_path):
    path = Path(db_path).absolute()
    for parent in {path.parent.resolve(), path.resolve().parent}:
        # Check the parent as well for control-plane/platform.sqlite3.
        for root in (parent, parent.parent) if parent.name == 'control-plane' else (parent,):
            if ((root / 'goldbach.sqlite3').exists() or (root / 'activity.sqlite3').exists()) and (
                    (root / 'report.json').exists() or (root / 'workspace.json').exists()):
                raise ValueError('旧服务禁止初始化三库目录，请在独立工作副本使用三库入口')
