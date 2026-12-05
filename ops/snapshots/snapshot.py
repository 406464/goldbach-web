"""Publish a fresh SQLite with public views only, or verify and install it on staging."""
import argparse
import contextlib
import fcntl
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time

LIMIT = 128 * 1024 * 1024
DIGEST = re.compile(r"[0-9a-f]{64}")
SCHEMA = {
    "metadata": ["epoch"],
    "public_views": ["desk", "kind", "data"],
    "records": ["desk", "run", "attempt", "data"],
}


def check(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity failure")
    objects = db.execute("SELECT type,name FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'").fetchall()
    if set(objects) != {("table", name) for name in SCHEMA}:
        raise ValueError("Unexpected snapshot schema")
    for name, columns in SCHEMA.items():
        if [row[1] for row in db.execute(f"PRAGMA table_info({name})")] != columns:
            raise ValueError("Unexpected snapshot columns")
    rows = db.execute("SELECT epoch FROM metadata").fetchall()
    if len(rows) != 1 or type(rows[0][0]) is not int or rows[0][0] > time.time() + 60:
        raise ValueError("Invalid snapshot time")
    if not db.execute("SELECT 1 FROM records WHERE desk='goldbach' LIMIT 1").fetchone():
        raise ValueError("Empty public records")
    return rows[0][0]


def build(document, target):
    with contextlib.closing(sqlite3.connect(target)) as db:
        db.executescript("CREATE TABLE metadata(epoch INTEGER);"
                         "CREATE TABLE public_views(desk TEXT,kind TEXT,data TEXT,PRIMARY KEY(desk,kind));"
                         "CREATE TABLE records(desk TEXT,run INTEGER,attempt INTEGER,data TEXT,PRIMARY KEY(desk,run,attempt));")
        db.execute("INSERT INTO metadata VALUES(?)", (document["time"],))
        for desk, views in document["desks"].items():
            for name in ("overview","tasks","rankings"):
                db.execute("INSERT INTO public_views VALUES(?,?,?)", (desk, name, json.dumps(views[name],ensure_ascii=False,separators=(",",":"))))
            for record in views["records"]:
                if set(record) - set("lemma_id kind verdict run_id run_attempt check_id".split()):
                    raise ValueError("Unexpected verdict field")
                db.execute("INSERT INTO records VALUES(?,?,?,?)", (desk, record["run_id"], record["run_attempt"], json.dumps(record,separators=(",",":"))))
        db.commit()
        check(db)


PAGE = 4096


def make_delta(previous, current):
    changed = bytearray(struct.pack(">Q", len(current)))
    for offset in range(0, len(current), PAGE):
        block = current[offset:offset+PAGE]
        if block != previous[offset:offset+len(block)]:
            changed.extend(struct.pack(">I", offset))
            changed.extend(block)
    return gzip.compress(changed, compresslevel=3, mtime=0)


def apply_delta(previous, patch):
    with gzip.GzipFile(fileobj=io.BytesIO(patch)) as stream:
        size, = struct.unpack(">Q", stream.read(8))
        if not 0 < size <= LIMIT: raise ValueError("Invalid delta size")
        result = bytearray(previous[:size])
        result.extend(bytes(size-len(result)))
        last = -1
        while header := stream.read(4):
            offset, = struct.unpack(">I", header)
            if offset <= last or offset % PAGE or offset >= size: raise ValueError("Invalid delta offset")
            length = min(PAGE, size-offset)
            block = stream.read(length)
            if len(block)!=length: raise ValueError("Truncated delta")
            result[offset:offset+length] = block
            last = offset
        return result


def public_file(tmp, path, data):
    draft=tmp/("new-"+path.name)
    draft.write_bytes(data)
    draft.chmod(0o644)
    draft.replace(path)


def publish(root, tmp):
    producer = Path(__file__).with_name("export_public.py")
    data = subprocess.check_output([sys.executable, "-IB", str(producer)], timeout=165)
    build(json.loads(gzip.decompress(data)), tmp / "data.sqlite")
    packed = tmp / "bundle.gz"
    with (tmp / "data.sqlite").open("rb") as src, gzip.open(packed, "wb", compresslevel=3) as dst:
        shutil.copyfileobj(src, dst)
    digest = hashlib.sha256(packed.read_bytes()).hexdigest()
    raw = (tmp/"data.sqlite").read_bytes()
    info = {"raw":hashlib.sha256(raw).hexdigest()}
    if (root/"latest").is_file():
        base = (root/"latest").read_text().strip()
        if DIGEST.fullmatch(base) and (root/(base+".gz")).is_file():
            previous = gzip.decompress((root/(base+".gz")).read_bytes())
            delta = make_delta(previous,raw)
            if len(delta)<packed.stat().st_size:
                public_file(tmp,root/(digest+".delta"),delta)
                info.update(base=base,patch=hashlib.sha256(delta).hexdigest())
    public_file(tmp,root/(digest+".info"),json.dumps(info).encode())
    packed.chmod(0o644)
    packed.replace(root / (digest + ".gz"))
    pointer = tmp / "latest"
    pointer.write_text(digest + "\n")
    pointer.chmod(0o644)
    pointer.replace(root / "latest")
    for p in sorted(root.glob("*.gz"), key=lambda p:p.stat().st_mtime_ns,reverse=True)[3:]:
        if DIGEST.fullmatch(p.stem):
            for suffix in (".gz",".info",".delta"):
                p.with_suffix(suffix).unlink(missing_ok=True)


def activate(root, tmp, digest, packed):
    if not DIGEST.fullmatch(digest) or hashlib.sha256(packed).hexdigest() != digest:
        raise ValueError("SHA-256 mismatch")
    draft = tmp / "draft.sqlite"
    with gzip.GzipFile(fileobj=io.BytesIO(packed)) as src, draft.open("wb") as dst:
        total = 0
        while block := src.read(1024*1024):
            total += len(block)
            if total > LIMIT: raise ValueError("Snapshot too large")
            dst.write(block)
    install_verified(root,tmp,digest,draft)


def install_verified(root,tmp,digest,draft):
    with contextlib.closing(sqlite3.connect(draft.as_uri()+"?immutable=1&mode=ro",uri=True)) as db:
        epoch = check(db)
    current = root / "active.sqlite"
    if current.exists():
        with contextlib.closing(sqlite3.connect(current.as_uri()+"?immutable=1&mode=ro",uri=True)) as db:
            if epoch < db.execute("SELECT epoch FROM metadata").fetchone()[0]:
                raise ValueError("Older snapshot")
    dest = root / f"{epoch}-{digest}.sqlite"
    draft.chmod(0o644)
    draft.replace(dest)
    link = tmp / "next"
    link.symlink_to(dest.name)
    link.replace(current)
    for p in sorted(root.glob("[0-9]*-*.sqlite"),reverse=True)[3:]:
        if re.fullmatch(r"[0-9]+-[0-9a-f]{64}\.sqlite",p.name): p.unlink()


def rollback(root, tmp):
    live = (root / "active.sqlite").resolve(strict=True)
    files = sorted(root.glob("[0-9]*-*.sqlite"), reverse=True)
    older = [p for p in files if p.name < live.name]
    if not older: raise ValueError("No earlier snapshot")
    candidate = older[0]
    with contextlib.closing(sqlite3.connect(candidate.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
        check(db)
    hold = tmp / "hold"
    hold.write_text(live.stem.rsplit("-",1)[1])
    hold.replace(root / ".hold")
    pointer = tmp / "next"
    pointer.symlink_to(candidate.name)
    pointer.replace(root / "active.sqlite")


def fetch(root, tmp):
    target = os.environ["SNAPSHOT_SSH_TARGET"]
    ssh = ["ssh","-F",os.environ["SNAPSHOT_SSH_CONFIG"],"-T",target]
    digest = subprocess.check_output(ssh+["latest"],timeout=20,text=True).strip()
    if not DIGEST.fullmatch(digest): raise ValueError("Invalid digest")
    hold = root / ".hold"
    if hold.exists() and hold.read_text()==digest: return
    current = root/"active.sqlite"
    if current.is_symlink() and current.readlink().name.endswith("-"+digest+".sqlite"): return
    info = json.loads(subprocess.check_output(ssh+["info-"+digest],timeout=20))
    if not DIGEST.fullmatch(info["raw"]): raise ValueError("Invalid source hash")
    delta = (current.is_symlink() and DIGEST.fullmatch(info.get("base","")) and
             current.readlink().name.endswith("-"+info["base"]+".sqlite"))
    packed = tmp/"download.gz"
    import resource
    def cap():
        resource.setrlimit(resource.RLIMIT_FSIZE,(LIMIT,LIMIT))
    with packed.open("wb") as out:
        subprocess.run(ssh+[("delta-"+digest) if delta else digest],stdout=out,check=True,timeout=65,preexec_fn=cap)
    body=packed.read_bytes()
    if delta:
        if hashlib.sha256(body).hexdigest()!=info["patch"]: raise ValueError("Delta SHA-256 mismatch")
        raw=apply_delta(current.read_bytes(),body)
        if hashlib.sha256(raw).hexdigest()!=info["raw"]: raise ValueError("Reconstructed SHA-256 mismatch")
        draft=tmp/"draft.sqlite"
        draft.write_bytes(raw)
        install_verified(root,tmp,digest,draft)
    else:
        activate(root,tmp,digest,body)
    print("snapshot", "delta" if delta else "full", "bytes",len(body),"digest",digest)
    hold.unlink(missing_ok=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=("publish","fetch","rollback"))
    parser.add_argument("root",type=Path)
    args=parser.parse_args()
    with (args.root/".snapshot.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(dir=args.root) as tmp:
            {"publish":publish, "fetch":fetch, "rollback":rollback}[args.mode](args.root,Path(tmp))
