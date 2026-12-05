"""Run on the production host. Only a new allowlisted public document leaves this process."""
import contextlib
import gzip
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

SOURCE=Path(os.environ['PRODUCTION_STATE'])
CAT=Path(os.environ['PRODUCTION_CATALOGUE'])
APP=Path(os.environ['PRODUCTION_APP'])
SLUG=re.compile(r'[a-z]+(?:-[a-z]+)*')
def pick(d,keys):return {k:d[k] for k in keys.split() if k in d}
def rank(r):
    v=pick(r,'handle name accepted points latest_accepted_at cuts heartbeat_points provider icon')
    if 'models' in r:v['models']=[rank(m) for m in r['models']]
    return v
def record(r):
    return pick(r,'lemma_id kind verdict run_id run_attempt check_id')
def sanitize_overview(x):
    o=pick(x,'catalogue_revision counts route_counts program_counts panel_counts available')
    o['tracks']=[pick(r,'id title description feeds') for r in x.get('tracks',[])]
    o['results']=[record(r) for r in x.get('results',[])]
    ds=x['desk'];d=pick(ds,'active sessions')
    d['activities']=[pick(r,'at kind lemma_id handle pr run_id') for r in ds.get('activities',[])]
    d['leaderboard']=[rank(r) for r in ds.get('leaderboard',[])]
    d['rankings']=pick(ds['rankings'],'contributors proofs latest_accepted_at all_time_total hour_total')
    for k in ('all_time','hour'):d['rankings'][k]=[rank(r) for r in ds['rankings'].get(k,[])]
    ag=ds.get('agent_rankings',{})
    d['agent_rankings']={k:[rank(r) for r in ag.get(k,[])] for k in ('models','harnesses','providers')}
    if 'totals' in ag:d['agent_rankings']['totals']={k:v for k,v in ag['totals'].items() if type(v) is int}
    o['desk']=d
    return o
def backup(src,dst):
    deadline=time.monotonic()+50
    def poll(status,remaining,total):
        if time.monotonic()>deadline:raise TimeoutError("snapshot budget exceeded")
    with contextlib.closing(sqlite3.connect(src.as_uri()+'?mode=ro',uri=True,timeout=.3)) as a, contextlib.closing(sqlite3.connect(dst)) as b:
        a.execute('pragma query_only=on');a.backup(b,pages=96,progress=poll,sleep=.04)
def main():
    os.umask(0o077);output={}
    catalogue=CAT.resolve(strict=True)
    desks=['goldbach',*json.loads((catalogue/'problems.json').read_bytes())]
    assert all(SLUG.fullmatch(s) for s in desks)
    with tempfile.TemporaryDirectory(prefix='gb-public-',dir='/dev/shm') as tmp:
        work=Path(tmp);state=work/'state';state.mkdir();cred=work/'dummy';cred.mkdir()
        (cred/'webhook').write_bytes(os.urandom(32).hex().encode())
        os.environ.update(STATE_DIRECTORY=str(state),CREDENTIALS_DIRECTORY=str(cred),GOLDBACH_TEST_DATA=str(catalogue),PUBLIC_ORIGIN='https://www.goldbach.tech')
        os.environ.pop('GOLDBACH_GITHUB_CLIENT_ID',None)
        for slug in desks:
            n=('verdicts' if slug=='goldbach' else slug)+'.sqlite3'
            if (SOURCE/n).exists():backup(SOURCE/n,state/n)
        if (SOURCE/'task-display.sqlite3').exists():
            backup(SOURCE/'task-display.sqlite3',state/'task-display.sqlite3')
        sys.path.insert(0,str(APP))
        spec=importlib.util.spec_from_file_location('server',APP/'server.py')
        server=importlib.util.module_from_spec(spec)
        server.DATA_SNAPSHOT=catalogue
        spec.loader.exec_module(server)
        for slug in desks:
            desk=server.DESKS[slug];board=server.board_snapshot(desk)
            overview=sanitize_overview(server.board_overview(desk,board))
            ranks,agents=server.rankings_snapshot(desk)
            rankings={k:[rank(r) for r in ranks[k]] for k in ('all_time','hour')}
            rankings.update({k:[rank(r) for r in agents.get(k,[])] for k in ('providers','models','harnesses')})
            rec=[]
            with desk.transaction() as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='verdicts'").fetchone():
                    projection=server.verdict_summary(manifest=False)
                    for body, in conn.execute(f'SELECT {projection} FROM verdicts ORDER BY run_id DESC,attempt DESC'):
                        rec.append(record(json.loads(body)))
            compact=server.catalogue_status(desk,board,{'view':'compact'})
            tasks=pick(compact,'manifest_sha256 manifest proved resolved refuted claims_closed catalogue_revision')
            tasks['desk']={'assignments':compact['desk']['assignments']}
            output[slug]=dict(overview=overview,rankings=rankings,records=rec,tasks=tasks)
        assert CAT.resolve()==catalogue
    assert output['goldbach']['records'] and output['goldbach']['rankings']['all_time']
    jsondata=json.dumps({'v':1,'time':int(time.time()),'desks':output},ensure_ascii=False,separators=(',',':')).encode()
    assert len(jsondata)<96*1024**2
    sys.stdout.buffer.write(gzip.compress(jsondata,compresslevel=3,mtime=0))
if __name__=='__main__':main()
