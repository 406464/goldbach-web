"""Serve a release to the host reverse proxy over its slot's Unix socket."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import os
from pathlib import Path
import socket
import socketserver
import sys
from threading import BoundedSemaphore, Thread, local
from uuid import uuid4
sys.path.insert(0, "/app/ops")
from runtime import request_handler

_OVERLOAD_BODY = b'{"error":"server_overloaded"}'
_OVERLOAD_RESPONSE = (
    b"HTTP/1.1 503 Service Unavailable\r\n"
    b"Content-Type: application/json; charset=utf-8\r\n"
    b"Cache-Control: no-store\r\n"
    b"X-Content-Type-Options: nosniff\r\n"
    b"Retry-After: 2\r\n"
    b"Connection: close\r\n"
    + f"Content-Length: {len(_OVERLOAD_BODY)}\r\n\r\n".encode("ascii")
    + _OVERLOAD_BODY
)


class Gateway(socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, server_address, RequestHandlerClass, bind_and_activate=True, *, max_workers=None, max_queued=None):
        workers = max_workers or int(os.getenv("GOLDBACH_MAX_WORKERS", "64"))
        if max_queued is None:
            raw_queued = os.getenv("GOLDBACH_MAX_QUEUED")
            queued = int(raw_queued) if raw_queued is not None else max(64, workers * 4)
        else:
            queued = int(max_queued)
        if queued < 0:
            raise ValueError("max_queued must be >= 0")
        self.route_active = None
        self.connection = local()
        self._max_queued = queued
        self._pending_slots = BoundedSemaphore(workers + queued)
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="http-worker")
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    def _reject_overloaded(self, request):
        try:
            request.settimeout(1.0)
            request.sendall(_OVERLOAD_RESPONSE)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)

    def process_request(self, request, client_address):
        if not self._pending_slots.acquire(blocking=False):
            self._reject_overloaded(request)
            return
        try:
            arrived_active = self.route_active is not None and self.route_active()
            self._pool.submit(self.process_request_thread, request, client_address, arrived_active)
        except BaseException:
            self._pending_slots.release()
            self.shutdown_request(request)
            raise

    def process_request_thread(self, request, client_address, arrived_active):
        self.connection.arrived_active = arrived_active
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self._pending_slots.release()
            self.shutdown_request(request)

    def server_close(self):
        super().server_close()
        self._pool.shutdown(wait=False, cancel_futures=True)

    def get_request(self):
        conn, _ = super().get_request()
        conn.settimeout(30)
        return conn, ("127.0.0.1", 0)

    def finish_request(self, request, address):
        request_handler()(request, address, self)

    def handle_error(self, request, client_address):
        _, exc, _ = sys.exc_info()
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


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


def serve_slot(path, *, active_socket=Path('/routing/active.sock')):
    candidate = path.with_name(f".site-{uuid4().hex}.sock")
    route_fd = None
    try:
        with Gateway(str(candidate), None) as server:
            if os.getenv("WEB_ENV") in ("staging", "production"):
                import runtime
                from phase1_writer import owns_socket

                own_socket = candidate.stat()
                runtime.phase1.is_active = lambda: owns_socket(active_socket, own_socket)
                runtime.phase1.scratch = path.parent
                runtime.phase1.route = active_socket
                server.route_active = runtime.phase1.is_active
            if (os.getenv("WEB_ENV") in ("staging", "production") and os.getenv("GOLDBACH_ANALYTICS_DSN")
                    and os.path.isdir("/routing")):
                import runtime

                route_fd = os.open(candidate, os.O_PATH | os.O_NOFOLLOW)
                runtime.analytics_route = ("/routing/active.sock", route_fd)
            request_handler()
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
        if route_fd is not None:
            runtime.analytics_route = None
            os.close(route_fd)
            if runtime.current_app is not None:
                runtime.current_app.ANALYTICS.close(2)
        candidate.unlink(missing_ok=True)


if __name__ == "__main__":
    serve_slot(Path("/socket/site.sock"))
