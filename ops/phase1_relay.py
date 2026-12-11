"""Pass an undispatched Unix connection to the new active slot once, before reading its HTTP bytes."""
from contextlib import suppress
import os
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
import socket
import stat
import sys
from uuid import uuid4


PREFIX = '.gb-relay-'


def copy_stream(client, upstream):
    with DefaultSelector() as ready:
        ready.register(client, EVENT_READ, upstream)
        ready.register(upstream, EVENT_READ, client)
        while ready.get_map():
            events = ready.select(timeout=60)
            if not events:
                break
            for key, _ in events:
                data = key.fileobj.recv(65536)
                if data:
                    key.data.sendall(data)
                else:
                    ready.unregister(key.fileobj)
                    with suppress(OSError):
                        key.data.shutdown(socket.SHUT_WR)
                    if key.fileobj is upstream:
                        return


def forward(client, route, slot):
    if client.family != socket.AF_UNIX:
        return False
    started = False
    try:
        peer = os.fsdecode(client.getpeername())
        if Path(peer.lstrip('\0')).name.startswith(PREFIX):
            return False  # Already forwarded. A second concurrent route change cannot cause a loop.
        link = route.readlink()
        if str(link) not in ('blue/site.sock', 'green/site.sock'):
            return False
        target = route.parent / link
        identity = target.stat()
        if not stat.S_ISSOCK(identity.st_mode) or os.path.samestat(identity, (slot/'site.sock').stat()):
            return False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as upstream:
            tag = PREFIX + uuid4().hex[:16]
            if sys.platform.startswith('linux'):
                upstream.bind('\0' + tag)
            else:
                name = slot / tag
                upstream.bind(str(name))
                name.unlink()  # getpeername still identifies this stream, without leaving a socket file.
            upstream.settimeout(5)
            upstream.connect(str(target))
            if route.readlink() != link or not os.path.samestat(target.stat(), identity):
                return False
            upstream.settimeout(60)
            # From here the active backend owns the request. Never retry even if it
            # commits a write and then closes before returning a complete response.
            started = True
            copy_stream(client, upstream)
            return True
    except (OSError, ValueError):
        return started
