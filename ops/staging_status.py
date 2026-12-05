"""Publish staging health from the release controller's private receipt."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ["RELEASE_ROOT"])
REPO = "Goldbach-Proofs/goldbach-web"


def publish():
    path=ROOT/"status.json"
    if not path.exists(): return
    status=json.loads(path.read_bytes())
    if status.get("branch")!="dev": raise ValueError("Expected the staging publisher")
    failed=status.get("failed_sha")
    sha=failed or status.get("active_sha")
    if not sha or not re.fullmatch("[0-9a-f]{40}",sha): return
    result="failure" if failed else "success"
    marker=ROOT/"published-health.json"
    record={"sha":sha,"state":result}
    if marker.exists() and json.loads(marker.read_bytes())==record: return
    subprocess.run(["gh","api","--method","POST","repos/"+REPO+"/statuses/"+sha,
                    "-f","state="+result,"-f","context=staging/health",
                    "-f","description="+("Staging health check failed" if failed else "Staging release passed health checks")],
                   check=True,stdout=subprocess.DEVNULL,timeout=20)
    temp=marker.with_suffix(".next");temp.write_text(json.dumps(record));os.replace(temp,marker)


if __name__=="__main__":
    while True:
        try: publish()
        except (OSError,ValueError,subprocess.SubprocessError) as exc:
            print(type(exc).__name__,file=sys.stderr,flush=True)
        time.sleep(5)
