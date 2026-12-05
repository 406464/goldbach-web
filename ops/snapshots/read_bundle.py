"""Forced SSH command for the unprivileged read-only staging principal."""
import os
import re
import shutil
import sys
from pathlib import Path
root = Path("/var/lib/goldbach-public-bundles")
arg = os.getenv("SSH_ORIGINAL_COMMAND", "")
if arg == "latest":
    path = root / "latest"
elif re.fullmatch("[a-f0-9]{64}", arg):
    path = root / (arg + ".gz")
elif match := re.fullmatch("(info|delta)-([a-f0-9]{64})",arg):
    path=root/(match[2]+"."+match[1])
else:
    raise SystemExit(2)
with path.open("rb") as file:
    shutil.copyfileobj(file,sys.stdout.buffer)
