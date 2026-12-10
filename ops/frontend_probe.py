"""Check the candidate backend before changing the serving socket or release pointer."""
from contextlib import closing
import json
import re


def check_homepage(connect, headers, health):
    # The runtime answers /health itself, so a release without the site frontend still passes it.
    stylesheet = health.get("static_stylesheet_url")
    marker = (re.escape(stylesheet.encode()) if isinstance(stylesheet, str) and stylesheet
              else rb'[^"]*site\.css(?:\?v=[^"]*)?')
    with closing(connect()) as conn:
        conn.request("GET", "/", headers=headers)
        response = conn.getresponse()
        if response.status != 200 or not response.getheader("Content-Type", "").startswith("text/html"):
            raise RuntimeError(f"Candidate homepage is not HTML (HTTP {response.status})")
        if not re.search(rb'href="' + marker + rb'"', response.read(1 << 20)):
            raise RuntimeError("Candidate homepage does not link the site stylesheet")


def check_candidate(connect, sha, *, stylesheet=None, headers=None):
    # Nginx removes the mirror's /goldbach/ prefix before forwarding the request.
    hosts = ("www.goldbach.tech", "www.movan.tech") if stylesheet is not None else (None,)
    for host in hosts:
        request_headers = dict(headers or {})
        request_headers["User-Agent"] = "Goldbach-HealthBot/1.0"
        if host:
            request_headers["Host"] = host
        with closing(connect()) as conn:
            conn.request("GET", "/health", headers=request_headers)
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"Candidate health returned HTTP {response.status} for {host or 'site'}")
            body = json.loads(response.read(65536))
        if body.get("status") != "ok" or body.get("site_revision") != sha:
            raise RuntimeError("Candidate health identity mismatch")
        if stylesheet is not None and body.get("static_stylesheet_url") != stylesheet:
            raise RuntimeError(f"Candidate CDN stylesheet mismatch for {host}")
        check_homepage(connect, request_headers, body)
