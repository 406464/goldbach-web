"""Read-only control-plane binding for local Desk callbacks on a paired working set."""
from contextlib import closing, contextmanager
import threading

from ..desk.three_db_lifecycle import Lifecycle, LifecycleError, _connect
from .store import PlatformStore


class CallbackReader:
    """The trusted bridge reads here, then rechecks identities inside its own writer."""
    pending_v3_only_counts = PlatformStore.pending_v3_only_counts
    rankings = PlatformStore.rankings
    list_submissions = PlatformStore.list_submissions

    def __init__(self, db):
        self._conn = db
        self._lock = threading.RLock()
        self._pending_counts_cache = {}


@contextmanager
def callback_reader(directory):
    """Do not run PlatformStore's legacy migrations, job dispatcher or HTTP server."""
    lifecycle = Lifecycle(directory)
    with closing(_connect(lifecycle.core_path)) as db:
        if lifecycle._identity(db) != lifecycle._workspace or db.execute('PRAGMA query_only').fetchone()[0] != 1:
            raise LifecycleError('未能安全打开同批次的只读控制面连接')
        yield CallbackReader(db)
