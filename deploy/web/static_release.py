"""Build, publish and identify one immutable release of public frontend assets."""
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError

from . import image_cdn, oss_cdn

EXTRA_FILES = {
    "discussion.js": "text/javascript", "presence.js": "text/javascript", "share-card.js": "text/javascript",
    "site.js": "text/javascript", "sponsor-upload.js": "text/javascript", "theme.js": "text/javascript",
    "share-card.css": "text/css", "sponsor-settings.css": "text/css",
}
STAGING_RECEIPT = Path(__file__).with_name("staging-frontend.sha256")


def files():
    from .community import QR_CODES, qr_asset

    result = {}
    for name, mime in (image_cdn.PUBLIC_FILES | EXTRA_FILES).items():
        path = image_cdn.ROOT / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing regular public release asset {name}")
        result[name] = mime, path.read_bytes()
    for path in QR_CODES:
        result[path[1:]] = "image/svg+xml", qr_asset(path)
    return result


def manifest(contents):
    hashes = {name: hashlib.sha256(data).hexdigest() for name, (_, data) in contents.items()}
    bundle = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"bundle": bundle, "files": hashes, "origin": image_cdn.ORIGIN}


def manifest_directory():
    state = os.environ.get("STATE_DIRECTORY")
    default = Path(state) / "asset-publications" if state else image_cdn.ROOT.parent / ".local" / "asset-publications"
    return Path(os.environ.get("GOLDBACH_STATIC_MANIFEST_DIR", default))


def marker(record):
    return manifest_directory() / (record["bundle"] + ".json")


def recorded(record):
    try:
        return json.loads(marker(record).read_bytes()) == record
    except (ValueError, OSError):
        return False


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=path.parent)
    temp = Path(filename)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        temp.chmod(0o644)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def publish(*, upload=True):
    oss_cdn.check_target()
    contents = files()
    record = manifest(contents)
    previous = recorded(record)
    prefix = f"assets/site/{record['bundle']}/"
    if upload and not previous:
        for name, (mime, data) in contents.items():
            oss_cdn.put(prefix + name, data, mime, immutable=True)
    for name, (mime, data) in contents.items():
        key = prefix + name
        try:
            oss_cdn.verify(key, data, mime)
        except HTTPError as exc:
            if not (upload and previous and exc.code in (403, 404, 410)):
                raise
            oss_cdn.put(key, data, mime, immutable=True)
            oss_cdn.verify(key, data, mime)
    if not previous:
        atomic(marker(record), json.dumps(record, sort_keys=True).encode())
    published_urls.cache_clear()
    return record


@cache
def published_urls(*, staging=False):
    try:
        record = manifest(files())
    except (OSError, ValueError):
        return {}
    staging_bundle = None
    if staging:
        try:
            staging_bundle = STAGING_RECEIPT.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            pass
    if staging_bundle == record["bundle"] or recorded(record):
        return {name: f"{image_cdn.ORIGIN}/assets/site/{record['bundle']}/{name}" for name in record["files"]}
    return {}


def serving_enabled():
    if os.getenv("WEB_ENV") == "staging":
        return os.getenv("GOLDBACH_STATIC_CDN", "1") == "1" and bool(published_urls(staging=True))
    return os.getenv("GOLDBACH_STATIC_CDN", os.getenv("GOLDBACH_PUBLISH_ASSETS", "0")) == "1"


def url(name):
    if serving_enabled():
        return published_urls(staging=os.getenv("WEB_ENV") == "staging").get(name)
    return None


def deployment_marker(sha):
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Expected the candidate Git commit SHA")
    return manifest_directory() / "releases" / (sha + ".json")


def prepare_deployment(sha, *, upload):
    path = deployment_marker(sha)
    record = publish(upload=upload)
    stylesheet = f"{record['origin']}/assets/site/{record['bundle']}/site.css"
    atomic(path, json.dumps({"site_revision": sha, "static_stylesheet_url": stylesheet}).encode())
    return stylesheet


def expected_stylesheet(sha):
    receipt = json.loads(deployment_marker(sha).read_bytes())
    css = receipt["static_stylesheet_url"]
    if receipt["site_revision"] != sha or not isinstance(css, str) or not re.fullmatch(
            re.escape(image_cdn.ORIGIN) + r"/assets/site/[0-9a-f]{64}/site\.css", css):
        raise ValueError("Invalid frontend deployment receipt")
    return css


def health(sha):
    stylesheet = url("site.css")
    ready = True
    if serving_enabled():
        ready = bool(stylesheet)
        if os.getenv("WEB_ENV") == "production" and ready:
            try:
                ready = stylesheet == expected_stylesheet(sha)
            except (OSError, ValueError, KeyError, TypeError):
                ready = False
    return (200 if ready else 503), {"status": "ok" if ready else "cdn_unavailable",
                                     "static_stylesheet_url": stylesheet}
