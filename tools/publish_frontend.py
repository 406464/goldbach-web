"""Publish the checked-in frontend for a production slot, or export a local release preview."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.web import static_release


def publish_local(directory, *, staging=False):
    record = static_release.publish()
    destination = Path(directory or os.environ.get("GOLDBACH_PREVIEW_DIR", ROOT / ".local" / "preview")).resolve()
    # Render with an anonymous, disposable DB and no publisher credentials.
    env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG",
                                           "GOLDBACH_PREVIEW_BASE_URL", "GOLDBACH_PREVIEW_DATA") if key in os.environ}
    env["GOLDBACH_STATIC_MANIFEST_DIR"] = str(static_release.marker(record).parent.resolve())
    html = subprocess.check_output([sys.executable, "-B", str(ROOT / "tools/render_frontend.py"), record["bundle"]], env=env)
    destination.mkdir(parents=True, exist_ok=True)
    with (destination / ".html-publish.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        static_release.atomic(destination / f"index-{record['bundle']}.html", html)
        static_release.atomic(destination / "index.html", html)
    if staging:
        # The offline staging slot can serve only the exact build verified by this publisher.
        static_release.atomic(static_release.STAGING_RECEIPT, (record["bundle"] + "\n").encode("ascii"))
    print(f"Published {len(record['files'])} frontend assets. Preview: {destination / 'index.html'}")


if __name__ == "__main__":
    # Release archives already contain the CI-checked build. Their filesystem can be read-only.
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployment", action="store_true", help="Verify and record the frontend for SITE_SHA")
    if parser.parse_args().deployment:
        print(static_release.prepare_deployment(os.environ["SITE_SHA"], upload=os.getenv("GOLDBACH_PUBLISH_ASSETS") == "1"))
    else:
        release = static_release.publish()
        print(f"Frontend release ready: {release['bundle']}")
