"""Fetch a pinned public dev archive as the staging release user."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen

REPO = "https://github.com/Goldbach-Proofs/goldbach-web.git"
REF = "refs/heads/dev"


def latest():
    try:
        result = subprocess.check_output(["git","ls-remote","--exit-code",REPO,REF],text=True,timeout=8)
        sha, ref = result.split()
        if ref != REF: raise ValueError("Unexpected ref")
    except (OSError, subprocess.SubprocessError):
        with urlopen("https://api.github.com/repos/Goldbach-Proofs/goldbach-web/git/ref/heads/dev",timeout=10) as response:
            item = json.load(response)
        if item["ref"] != REF or item["object"]["type"] != "commit": raise ValueError("Unexpected ref")
        sha = item["object"]["sha"]
    if not re.fullmatch("[a-f0-9]{40}",sha): raise ValueError("Invalid revision")
    return sha


def extract(root, sha):
    dest = root / sha
    if not dest.is_dir():
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            tmp=Path(tmp)
            blob=tmp/"web.tgz"
            subprocess.run(["curl","-fsSL","--connect-timeout","12","--max-time","180","--max-filesize","16000000","-o",str(blob),
                            "https://codeload.github.com/Goldbach-Proofs/goldbach-web/tar.gz/"+sha],check=True)
            prefix="goldbach-web-"+sha
            with tarfile.open(blob,"r:gz") as tar:
                members=tar.getmembers()
                if sum(m.size for m in members)>64*1024**2 or any(
                        m.name.split("/")[0]!=prefix or ".." in Path(m.name).parts or
                        not (m.isfile() or m.isdir()) for m in members):
                    raise ValueError("Unexpected release archive")
                tar.extractall(tmp,members=members,filter="data")
            pkg=tmp/prefix
            (pkg/"deploy/.site-revision").write_text(sha+"\n")
            pkg.rename(dest)
    if (dest/"deploy/.site-revision").read_text().strip()!=sha:
        raise ValueError("Unexpected release identity")


if __name__=="__main__":
    sha=latest()
    extract(Path(sys.argv[1]),sha)
    print(sha)
