"""Exercise operator approval and its revocation using synthetic source files only."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys

if __package__:
    from .test_sqlite_3db_migration import SnapshotFixture
else:
    from test_sqlite_3db_migration import SnapshotFixture

ROOT = Path(__file__).resolve().parents[1]
SHA = 'e' * 40


class ApprovalTests(SnapshotFixture):
    def setUp(self):
        super().setUp()
        self.edit('platform', "UPDATE desks SET visibility='reserve' WHERE slug != 'goldbach'")
        self.edit('task-display', """INSERT INTO display_heartbeat_credits(
            desk,lease_id,hour_index,github_uid,handle,gap,points,credited_at)
            VALUES('goldbach',123,1,1,'fixture','fixture',1,1700000000)""")
        self.migrate()
        self.control = self.parent / "control"
        self.control.mkdir()
        self.catalogue = self.graph.parent
        for name, data in [('gaps.json','{"gaps": [], "tracks": []}'),('problems.json','{}'),
                           ('history.json','[]'),('revision','d'*40)]:
            (self.catalogue/name).write_text(data)
        self.marker = self.control / ('phase1-production-'+SHA) / 'approved.json'

    def command(self, action, *extra, ok=True):
        result = subprocess.run([sys.executable, '-B', str(ROOT/'ops/phase1_gate.py'), action,
            '--state-dir', str(self.control), '--environment', 'production', '--site-sha', SHA, *extra],
            capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode == 0, ok, result.stderr[-1300:])

    @contextmanager
    def running(self, sha=SHA):
        env = dict(os.environ, WEB_ENV='production', SITE_SHA=sha, GOLDBACH_STATIC_CDN='0',
                   GOLDBACH_IMAGE_CDN='0', PUBLIC_ORIGIN='http://127.0.0.1',
                   DATA_ROOT=str(self.parent/'no-current'), RELEASE_ROOT=str(self.parent),
                   CREDENTIALS_DIRECTORY=str(self.parent), STATE_DIRECTORY=str(self.control))
        with subprocess.Popen([sys.executable,'-B',str(ROOT/'ops/runtime.py')], env=env,
                              stdout=subprocess.PIPE, text=True) as proc:
            try:
                port = int(proc.stdout.readline())
                def get(url='/health', method='GET', expected=200):
                    with closing(HTTPConnection('127.0.0.1',port,timeout=10)) as conn:
                        conn.request(method,url)
                        resp = conn.getresponse()
                        self.assertEqual(resp.status,expected)
                        data = resp.read()
                        return json.loads(data) if url=='/health' else data
                yield get
            finally:
                proc.terminate()
                proc.wait(timeout=10)

    def test_open_is_bound_to_verified_files_and_release_then_hold(self):
        options = ('--backup-root', str(self.root), '--merged-dir', str(self.out),
                   '--catalogue', str(self.catalogue))
        self.command('open-readonly', *options, ok=False)
        self.assertFalse(self.marker.exists())
        with self.running() as get:
            self.assertTrue(get()['maintenance'])
            self.command('open-readonly', *options, '--confirm-writers-stopped')
            self.assertEqual(get()['mode'],'three-db-readonly')
            self.assertFalse(get()['writes_enabled'])
            self.assertNotIn('服务器维护中'.encode(),get('/'))
            get('/api/overview?lang=zh')
            get('/api/desk/claim','POST',503)
            with self.running('f'*40) as other:
                self.assertTrue(other()['maintenance'])
            with self.running() as restarted:
                self.assertFalse(restarted()['maintenance'])
            batch = self.marker.parent/json.loads(self.marker.read_bytes())['batch']
            (batch/'catalogue/history.json').write_text('[{}]')
            self.assertTrue(get()['maintenance'])
            self.command('hold')
            self.assertFalse(self.marker.exists())
            self.assertTrue((batch/'work/goldbach.sqlite3').exists())
            self.assertTrue(get()['maintenance'])

    def test_damaged_batch_and_broken_approval_never_start_legacy(self):
        with (self.out/'activity.sqlite3').open('ab') as f:
            f.write(b'damage')
        self.command('open-readonly','--backup-root',str(self.root),'--merged-dir',str(self.out),
                     '--catalogue',str(self.catalogue),'--confirm-writers-stopped',ok=False)
        self.assertFalse(self.marker.exists())
        self.marker.write_text('{')
        with self.running() as get:
            self.assertTrue(get()['maintenance'])
            get('/api/tasks', expected=503)
        self.assertFalse((self.control/'verdicts.sqlite3').exists())
