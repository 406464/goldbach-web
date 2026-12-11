"""Two offline Compose slots. Promote only after a local authenticated health check."""
import base64
import fcntl
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import pwd
import re
import socket
import subprocess
import sys
import tempfile
import time

HERE=Path(__file__).resolve().parent
ROOT=Path(os.environ["COMPOSE_ROOT"])
RECEIPT=ROOT/"receipt"
STATUS=RECEIPT/"status.json"
RELEASES=Path(os.environ["RELEASES"])
USER=pwd.getpwnam(os.environ["STAGING_USER"])


def atomic(path, data):
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as file:
        json.dump(data,file)
        os.fchmod(file.fileno(),0o644)
    os.replace(file.name,path)


def health(slot, sha):
    cred=(Path(os.environ["CREDENTIALS_DIRECTORY"])/"staging-basic").read_bytes().strip()
    headers={"Authorization":"Basic "+base64.b64encode(cred).decode(),
             "User-Agent":"Goldbach-HealthBot/1.0"}
    for path in ("/health","/"):
        conn=HTTPConnection("localhost",timeout=4)
        conn.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        conn.sock.settimeout(4)
        try:
            conn.sock.connect(str(ROOT/slot/"site.sock"))
            conn.request("GET",path,headers=headers)
            response=conn.getresponse()
            if path=="/health":
                result=json.loads(response.read(65536))
                if response.status!=200 or result.get("site_revision")!=sha or result.get("status")!="ok":
                    raise ValueError("Health identity mismatch")
                continue
            # Same rule as ops/frontend_probe.py, which ships in the runtime image, not on this host.
            css=result.get("static_stylesheet_url")
            marker=re.escape(css.encode()) if isinstance(css,str) and css else rb'[^"]*site\.css(?:\?v=[^"]*)?'
            if (response.status!=200 or not response.getheader("Content-Type","").startswith("text/html")
                    or not re.search(rb'href="'+marker+rb'"',response.read(1<<20))):
                raise ValueError("Homepage does not serve the site frontend")
        finally:
            conn.close()


def select(slot,sha,old,hold=None):
    # Treat the serving symlink as authoritative even after a host crash.
    health(slot,sha)
    tmp=ROOT/".next"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(slot+"/site.sock")
    os.replace(tmp,ROOT/"active.sock")
    atomic(STATUS,dict(branch="dev",active_sha=sha,active_slot=slot,previous_sha=old,
                       hold_sha=hold,failed_sha=None,error=None,updated_at=time.time()))


def update(mode):
    current=ROOT/"active.sock"
    status=json.loads(STATUS.read_bytes()) if STATUS.exists() else {}
    slot=current.readlink().parts[0] if current.is_symlink() else None
    meta=lambda color: json.loads((RECEIPT/(color+".json")).read_bytes())["sha"]
    old=meta(slot) if slot else None
    other="blue" if slot!="blue" else "green"
    if mode=="rollback":
        select(other,meta(other),old,hold=old)
        return
    if mode=="resume" and status.get("hold_sha"):
        status["hold_sha"]=None
        atomic(STATUS,status)
    cmd=["runuser","-u",USER.pw_name,"--",sys.executable,str(HERE/"fetch_release.py"),str(RELEASES)]
    sha=subprocess.check_output(cmd,text=True,timeout=215).strip()
    if not re.fullmatch("[0-9a-f]{40}",sha): raise ValueError("Unexpected release SHA")
    if sha==old:
        health(slot,sha)
        if status.get("active_sha")!=sha: select(slot,sha,status.get("active_sha"))
        return
    if sha in (status.get("hold_sha"),status.get("failed_sha")) and mode!="resume": return
    path=ROOT/other
    path.mkdir(mode=0o755,exist_ok=True)
    os.chown(path,USER.pw_uid,USER.pw_gid)
    env=dict(os.environ,STAGING_UID=str(USER.pw_uid),STAGING_GID=str(USER.pw_gid),SITE_SHA=sha,
             RELEASE_PATH=str(RELEASES/sha),RECEIPT_ROOT=str(RECEIPT),SLOT_PATH=str(path))
    try:
        subprocess.run(["docker","compose","--project-name","goldbach-"+other,"-f",str(HERE/"compose.yaml"),
                        "up","-d","--force-recreate","--no-build"],env=env,check=True,timeout=50)
        deadline=time.monotonic()+120  # The old slot serves traffic during the three-DB preview.
        while True:
            try: health(other,sha);break
            except (OSError,ValueError):
                if time.monotonic()>deadline: raise
                time.sleep(.25)
        atomic(RECEIPT/(other+".json"), {"sha":sha})
        select(other,sha,old)
    except Exception as exc:
        atomic(STATUS,dict(status,branch="dev",active_sha=old,failed_sha=sha,error=type(exc).__name__))
        raise
    # Only the downloader user removes validated release names, never a root recursive delete.
    keep={sha,old}
    for pkg in sorted(RELEASES.iterdir(),key=lambda p:p.stat().st_mtime_ns,reverse=True):
        if re.fullmatch("[0-9a-f]{40}",pkg.name) and pkg.name not in keep:
            if len(keep)<4: keep.add(pkg.name)
            else: subprocess.run(["runuser","-u",USER.pw_name,"--","rm","-rf","--",str(pkg)],check=True)


if __name__=="__main__":
    mode=sys.argv[1] if len(sys.argv)>1 else "update"
    if mode not in ("update","rollback","resume"): raise SystemExit("Expected update, rollback or resume")
    with (ROOT/"control.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        update(mode)
