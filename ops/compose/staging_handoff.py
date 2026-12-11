"""Staging dev release adapter. Install with the shared host and guest modules."""
import base64
from dataclasses import dataclass
from pathlib import Path
import sys

if __package__:
    from .three_db_handoff import ReleaseHost, execute, full, load, main, need
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from three_db_handoff import ReleaseHost, execute, full, load, main, need


@dataclass(frozen=True)
class Host(ReleaseHost):
    compose: Path = Path('/var/lib/goldbach-compose')
    site: Path = Path('/srv/goldbach-staging')
    policy: Path = Path('/etc/goldbach-web/staging-three-db.json')
    runtime: Path = Path('/run/goldbach-staging-handoff')
    prefix: str = 'goldbach-'
    env = 'staging'
    lock_name = 'control.lock'

    @property
    def state(self):
        return self.site / 'database'

    @property
    def credentials(self):
        return self.site / 'credentials'

    @property
    def checkpoints(self):
        return self.site / 'phase1-auto-checkpoints'

    def route(self):
        slot = self.active_slot()
        status = load(self.compose / 'receipt/status.json')
        sha = status['active_sha']
        need(status['branch'] == 'dev' and status['active_slot'] == slot and full(sha, 40)
             and load(self.compose / ('receipt/' + slot + '.json'))['sha'] == sha, 'invalid staging receipt')
        return status

    def headers(self):
        key = (self.credentials / 'staging-basic').read_bytes().strip()
        return {'Authorization': 'Basic ' + base64.b64encode(key).decode(), 'User-Agent': 'Goldbach-HealthBot/1.0'}


if __name__ == '__main__':
    main(Host(), sys.argv[1:])
