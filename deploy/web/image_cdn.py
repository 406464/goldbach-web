"""Direct URLs for published public images. Never perform network I/O in a page request."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import cache
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.request import Request, urlopen


ORIGIN = "https://static.goldbach.tech"
ROOT = Path(__file__).resolve().parents[1]
RECEIPT = Path(__file__).with_name("published-images.json")
PUBLIC_FILES = {"goldbach-icon.svg": "image/svg+xml", "wechat.svg": "image/svg+xml",
                "stage-results.png": "image/png", "participation-github-star.jpg": "image/jpeg",
                "agent-icons.svg": "image/svg+xml", "site.css": "text/css"}


def enabled():
    default = "1" if os.environ.get("WEB_ENV") in ("production", "staging") else "0"
    return os.environ.get("GOLDBACH_IMAGE_CDN", default) == "1"


@cache
def publication():
    # This receipt belongs to the production bucket. Other environments opt in only
    # when rendering a mirror of its public data; independent databases can reuse IDs.
    data = json.loads(RECEIPT.read_text(encoding="utf-8"))
    return data["bundle"], data["files"], frozenset(data["logos"])


def asset_files():
    from .community import QR_CODES, qr_asset

    for name, mime in PUBLIC_FILES.items():
        path = ROOT / name
        if path.is_file():
            yield name, mime, path.read_bytes()
    for path in QR_CODES:
        yield path[1:], "image/svg+xml", qr_asset(path)


@cache
def published_assets():
    bundle, hashes, _ = publication()
    urls = {name: f"{ORIGIN}/assets/site/{bundle}/{name}" for name, _, content in asset_files()
            if hashlib.sha256(content).hexdigest() == hashes.get(name)}
    # The stylesheet refers to the platform icon relative to its own URL.
    if "goldbach-icon.svg" not in urls:
        urls.pop("site.css", None)
    return urls


def asset_url(name):
    from . import static_release

    return static_release.url(name) or (published_assets().get(name) if enabled() else None)


# Revisions uploaded after the release receipt can become visible without deploying again.
# At most two HEADs run concurrently. A missing object keeps its original public endpoint.
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="image-cdn")
_lock = Lock()
_pending = set()
_recent = OrderedDict()
_receipt_fresh_until = monotonic() + 3600


def _check_logo(name, url):
    ready = False
    try:
        with urlopen(Request(url, method="HEAD", headers={"Accept-Encoding": "identity"}), timeout=4) as response:
            ready = (response.status == 200 and response.geturl() == url
                     and response.headers.get_content_type() == "image/png"
                     and int(response.headers.get("Content-Length", 0)) > 0)
    except (OSError, HTTPException, ValueError):
        pass
    finally:
        with _lock:
            _recent[name] = (ready, monotonic() + (3600 if ready else 60))
            _recent.move_to_end(name)
            if len(_recent) > 4096:
                _recent.popitem(last=False)
            _pending.discard(name)


def logo_url(ident, revision, prefix):
    """Called only for revisions selected by the public moderation query."""
    name = f"{int(ident)}-{int(revision)}.png"
    local = f"{prefix}sponsors/logo/{name}"
    if not enabled():
        return local
    url = f"{ORIGIN}/uploads/sponsors/{name}"
    in_receipt = name in publication()[2]
    now = monotonic()
    if in_receipt and now < _receipt_fresh_until:
        return url
    with _lock:
        ready, expires = _recent.get(name, (in_receipt, 0))
        if expires > now:
            return url if ready else local
        if name not in _pending and len(_pending) < 16:
            _pending.add(name)
            _pool.submit(_check_logo, name, url)
    return url if ready else local
