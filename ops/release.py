"""Independent branch watcher with health-gated, draining local backends."""
import base64
import contextlib
import http.client
import json
import os
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from content import SHA, git
from frontend_probe import check_candidate

root=Path(os.environ["RELEASE_ROOT"]).resolve()
env=os.environ["WEB_ENV"]
branch={"staging":"dev","production":"main"}[env]
remote=os.environ["WEB_REMOTE"]
lock=threading.Lock()
active=None
ending=threading.Event()


def write_status(**fields):
    path=root/"status.json"
    status=json.loads(path.read_bytes()) if path.exists() else {}
    status.update(fields,branch=branch,updated_at=time.time())
    pending=path.with_suffix(".next")
    pending.write_text(json.dumps(status)); os.replace(pending,path)
    journal=root/"events.jsonl"
    if journal.exists() and journal.stat().st_size>1024**2:
        os.replace(journal,root/"events.previous.jsonl")
    with journal.open("a") as events:
        events.write(json.dumps(status)+"\n")


class Backend:
    def __init__(self,sha,stylesheet=None):
        self.sha=sha; self.users=0; self.retired=False
        folder=root/"releases"/sha
        self.log=(root/"service.log").open("ab",buffering=0)
        self.process=subprocess.Popen([sys.executable,"-B",str(folder/"ops/runtime.py")],
                                     stdout=subprocess.PIPE,stderr=self.log,env=dict(os.environ,SITE_SHA=sha),start_new_session=True)
        try:
            import selectors
            with selectors.DefaultSelector() as ready:
                ready.register(self.process.stdout,selectors.EVENT_READ)
                if not ready.select(35): raise RuntimeError("backend startup timed out")
                self.port=int(self.process.stdout.readline())
            self.check(stylesheet)
        except BaseException:
            self.stop();raise

    def check(self,stylesheet=None):
        headers={}
        if env=="staging":
            pair=(Path(os.environ["CREDENTIALS_DIRECTORY"])/"staging-basic").read_bytes().strip()
            headers["Authorization"]="Basic "+base64.b64encode(pair).decode()
        check_candidate(lambda: http.client.HTTPConnection("127.0.0.1",self.port,timeout=5),
                        self.sha, stylesheet=stylesheet, headers=headers)

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try: self.process.wait(timeout=4)
            except subprocess.TimeoutExpired: self.process.kill(); self.process.wait()
        self.log.close()


def link(name,target):
    pointer=root/name; pending=root/(name+".next")
    pending.unlink(missing_ok=True);pending.symlink_to(target);os.replace(pending,pointer)


def select(sha,stylesheet=None):
    global active
    prev=active
    candidate=Backend(sha,stylesheet)
    try:
        with lock:
            if prev: link("previous","releases/"+prev.sha)
            link("current","releases/"+sha)
            active=candidate
            if prev: prev.retired=True
            stop=prev and prev.users==0
    except BaseException:
        candidate.stop();raise
    if stop: prev.stop()


def archive(db,sha,target):
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage=Path(tmp)/"app";stage.mkdir()
        with subprocess.Popen(["git","-C",str(db),"archive",sha],stdout=subprocess.PIPE) as proc:
            subprocess.run(["tar","xf","-","-C",stage],stdin=proc.stdout,check=True)
            if proc.wait(): raise RuntimeError("archive failed")
        (stage/"deploy/.site-revision").write_text(sha+"\n")
        stage.rename(target)


def check_dev(folder,sha):
    if env!="staging": return
    result=subprocess.run(["sh",str(folder/"ops/check.sh")],cwd=folder,
                          env={"PATH":str(Path(sys.executable).parent)+os.pathsep+os.environ["PATH"],
                               "HOME":str(root/"check-home"),"LANG":"en_US.UTF-8"},
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=100)
    (root/"check.log").write_bytes(result.stdout)
    if os.getenv("PUBLISH_GITHUB_STATUS")=="1":
        state="failure" if result.returncode else "success"
        subprocess.run(["gh","api","--method","POST",
                        "repos/Goldbach-Proofs/goldbach-web/statuses/"+sha,
                        "-f","context=web/checks","-f","state="+state,"-f","description=Web unit and static checks"],
                       stdout=subprocess.DEVNULL,check=True,timeout=20)
    if result.returncode: raise RuntimeError("web checks failed")


def update():
    start=time.monotonic()
    ref="refs/heads/"+branch
    line=subprocess.check_output(["git","ls-remote","--exit-code",remote,ref],timeout=18,text=True)
    sha,refname=line.split()
    if not SHA.fullmatch(sha) or refname!=ref: raise RuntimeError("unexpected branch reference")
    state=root/"status.json"
    last=json.loads(state.read_bytes()) if state.exists() else {}
    if active and active.process.poll() is not None: select(active.sha)
    if (active and active.sha==sha) or last.get("failed_sha")==sha: return
    db=root/"code.git";folder=root/"releases"/sha
    if not folder.exists():
        git(db,"fetch","--quiet","--no-tags","--depth=1",remote,ref,timeout=90)
        if git(db,"rev-parse","FETCH_HEAD").decode().strip()!=sha: return
        archive(db,sha,folder)
    before=active.sha if active else None
    try:
        check_dev(folder,sha)
        upload = os.getenv("GOLDBACH_PUBLISH_ASSETS", "0")
        serve_cdn = os.getenv("GOLDBACH_STATIC_CDN", upload) == "1"
        stylesheet = None
        if env == "production" and (upload == "1" or serve_cdn):
            stylesheet = subprocess.check_output(
                [sys.executable, "-B", str(folder / "tools/publish_frontend.py"), "--deployment"],
                cwd=folder, env=dict(os.environ, SITE_SHA=sha), text=True, timeout=600).strip()
        select(sha, stylesheet if serve_cdn else None)
    except Exception as exc:
        write_status(failed_sha=sha,error=str(exc)[:160],active_sha=before,rollback_to=before)
        raise
    write_status(active_sha=sha,previous_sha=before,failed_sha=None,error=None,rollback_to=None,seconds=round(time.monotonic()-start,3))
    keep={sha,before}
    for p in sorted(folder.parent.iterdir(),key=lambda p:p.stat().st_mtime_ns,reverse=True):
        if not SHA.fullmatch(p.name) or p.name in keep: continue
        if len(keep)<4: keep.add(p.name)
        else: shutil.rmtree(p)


class Forward(socketserver.BaseRequestHandler):
    def handle(self):
        with lock:
            backend=active
            if backend: backend.users+=1
        if not backend:
            self.request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n");return
        try:
            with socket.create_connection(("127.0.0.1",backend.port),timeout=10) as upstream:
                self.request.settimeout(60);upstream.settimeout(60)
                def copy(src,dst):
                    with contextlib.suppress(OSError):
                        while block:=src.recv(65536): dst.sendall(block)
                    with contextlib.suppress(OSError): dst.shutdown(socket.SHUT_WR)
                tx=threading.Thread(target=copy,args=(self.request,upstream),daemon=True);tx.start()
                copy(upstream,self.request)
                with contextlib.suppress(OSError): self.request.shutdown(socket.SHUT_RD)
                tx.join(2)
        finally:
            with lock:
                backend.users-=1
                stop=backend.retired and backend.users==0
            if stop:backend.stop()


class Gateway(socketserver.ThreadingTCPServer):
    allow_reuse_address=True
    daemon_threads=True


def watch():
    while not ending.is_set():
        start=time.monotonic()
        try: update()
        except Exception as exc: print(type(exc).__name__,str(exc)[:240],file=sys.stderr,flush=True)
        ending.wait(max(0,60-(time.monotonic()-start)))


if __name__=="__main__":
    root.mkdir(parents=True,exist_ok=True)
    import fcntl
    lease=(root/"publisher.lock").open("a");fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
    (root/"releases").mkdir(exist_ok=True)
    (root/"check-home").mkdir(mode=0o700,exist_ok=True)
    if not (root/"code.git").exists(): subprocess.run(["git","init","--bare","-q",root/"code.git"],check=True)
    with Gateway(("127.0.0.1",int(os.environ["WEB_PORT"])),Forward) as gateway:
        if (root/"current").exists():select((root/"current").resolve().name)
        threading.Thread(target=watch,daemon=True).start()
        def halt(*_):
            ending.set();threading.Thread(target=gateway.shutdown,daemon=True).start()
        signal.signal(signal.SIGTERM,halt)
        try:gateway.serve_forever()
        finally:
            if active:active.stop()
