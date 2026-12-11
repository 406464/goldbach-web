"""Production main release adapter. Disabled without a host-owned, pinned policy."""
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
    compose: Path = Path('/opt/goldbach-web-compose')
    site: Path = Path('/var/lib/private/goldbach-web')
    policy: Path = Path('/etc/goldbach-web-compose/production-three-db.json')
    runtime: Path = Path('/run/goldbach-production-handoff')
    prefix: str = 'goldbach-prod-'
    credentials: Path = Path('/etc/goldbach-web-compose/credentials')
    checkpoints: Path = Path('/var/backups/goldbach-three-db-handoff')
    env = 'production'
    lock_name = 'release.lock'
    probe_timeout = 120  # The first read/write request also validates the live SQLite set.

    @property
    def state(self):
        return self.site

    def headers(self):
        return {'User-Agent': 'Goldbach-HealthBot/1.0'}

    def slot_matches(self, reported, actual):
        # Production publishes its slot in prod-release-status.json. Some revisions
        # have no separate receipt/status.json for the application's health response.
        return reported is None or reported == actual

    def route(self):
        slot = self.active_slot()
        status = load(self.compose / 'receipt/prod-release-status.json')
        sha = status['active_sha']
        check = status.get('ci_check_id')
        need(status['repo'] == 'Goldbach-Proofs/goldbach-web' and status['branch'] == 'main'
             and status['active_slot'] == slot and full(sha, 40)
             and (self.compose / 'releases/MAIN_SHA').read_text(encoding='ascii').strip() == sha
             and type(check) is int and check > 0, 'unverified production release receipt')
        return status


if __name__ == '__main__':
    main(Host(), sys.argv[1:])
