from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3


def staging_banner(database):
    label = "等待首次同步"
    if database:
        try:
            uri = Path(database).as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                epoch, = db.execute("SELECT epoch FROM metadata").fetchone()
            label = datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        except (OSError, ValueError, TypeError, sqlite3.Error):
            label = "暂不可用"
    return ('<aside role="status" style="background:#ffd443;color:#191400;text-align:center;'
            'padding:8px;font-weight:bold">STAGING 预发环境 · 公开数据快照更新时间 '
            + label + '</aside>').encode()
