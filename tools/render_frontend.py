"""Render the same signed-out Chinese homepage as the web server for a local release."""
from html import escape, unescape
import importlib.util
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import tempfile
from urllib.parse import urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
sys.path.insert(0, str(DEPLOY))
from web.handler_get import render_homepage
from web import static_release

APP_LINK = re.compile(r'(<(?:a|script|details)\b[^<>]*?\s(?:href|data-site-script|data-endpoint)=")([^"<>]+)"')


def render(expected_bundle):
    base = os.getenv("GOLDBACH_PREVIEW_BASE_URL", "http://127.0.0.1:18931").rstrip("/") + "/"
    url = urlsplit(base)
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Invalid preview site URL")
    source = Path(os.getenv("GOLDBACH_PREVIEW_DATA", ROOT / "tests/fixtures"))
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        catalogue = work / "catalogue"
        catalogue.mkdir()
        for name in ("gaps.json", "problems.json"):
            shutil.copyfile(source / name, catalogue / name)
        (catalogue / "revision").write_text("")
        (work / "webhook").write_bytes(secrets.token_bytes(32))
        os.environ.update(WEB_ENV="local", PUBLIC_ORIGIN=base.rstrip("/"), GOLDBACH_STATIC_CDN="1",
                          GOLDBACH_IMAGE_CDN="1", STATE_DIRECTORY=temp, CREDENTIALS_DIRECTORY=temp)
        if static_release.manifest(static_release.files())["bundle"] != expected_bundle or not static_release.published_urls():
            raise ValueError("The checked-out frontend differs from the published preview release")
        spec = importlib.util.spec_from_file_location("goldbach_preview", DEPLOY / "server.py")
        app = importlib.util.module_from_spec(spec)
        app.DATA_SNAPSHOT = catalogue
        spec.loader.exec_module(app)
        try:
            page = render_homepage(app, "goldbach", "zh", {})
        finally:
            app.stop_background_threads()
    # The ranking sprite uses fetch and file previews do not have the production CORS origin.
    sprite = (DEPLOY / "agent-icons.svg").read_text().replace("<svg ", '<svg id="agent-brand-sprite" ', 1)
    page = page.replace("</body>", sprite + "\n</body>", 1)

    def link(match):
        value = unescape(match[2])
        if value.startswith(("#", "//")) or urlsplit(value).scheme:
            return match[0]
        return f'{match[1]}{escape(urljoin(base, value), quote=True)}"'

    return APP_LINK.sub(link, page)


if __name__ == "__main__":
    sys.stdout.buffer.write(render(sys.argv[1]).encode())
