"""Serve a release to the host reverse proxy over its slot's Unix socket."""
from http.client import HTTPConnection
import os
from pathlib import Path
import socket
import socketserver
import sys
from threading import Thread
from uuid import uuid4
sys.path.insert(0, "/app/ops")
from runtime import request_handler


class Gateway(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128

    def get_request(self):
        conn, _ = super().get_request()
        conn.settimeout(30)
        return conn, ("127.0.0.1", 0)

    def finish_request(self, request, address):
        request_handler()(request, address, self)


def connect_to(path):
    conn = HTTPConnection("localhost", timeout=5)
    conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.sock.settimeout(5)
    try:
        conn.sock.connect(str(path))
    except OSError:
        conn.close()
        raise
    return conn


def serve_slot(path):
    request_handler()
    candidate = path.with_name(f".site-{uuid4().hex}.sock")
    try:
        with Gateway(str(candidate), None) as server:
            server.server_name = "localhost"
            server.server_port = 0
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                if os.getenv("WEB_ENV") == "production" and os.getenv("GOLDBACH_STATIC_CDN") == "1":
                    from frontend_probe import check_candidate
                    from web import static_release

                    sha = os.environ["SITE_SHA"]
                    check_candidate(lambda: connect_to(candidate), sha, stylesheet=static_release.expected_stylesheet(sha))
                candidate.chmod(0o666)
                candidate.replace(path)
                worker.join()
            finally:
                server.shutdown()
                worker.join()
    finally:
        candidate.unlink(missing_ok=True)


if __name__ == "__main__":
    serve_slot(Path("/socket/site.sock"))
