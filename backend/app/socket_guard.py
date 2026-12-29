"""Limits what Socket.IO connections that never sign in can hold open.

Every open connection keeps one of the server's request threads, and Socket.IO
answers before Flask does, so neither the rate limits nor the sign-in checks
see it. Without this anyone could hold every thread and take the panel offline
without an account.
"""
import ipaddress
import logging
import socket
import threading
from urllib.parse import parse_qs

from werkzeug.middleware.proxy_fix import ProxyFix

from app.utils.worker_threads import share_of_threads

logger = logging.getLogger(__name__)

_guard = None


def _is_loopback(address):
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


class _Waiting:
    """A connection that has not signed in yet."""

    def __init__(self, address, timer):
        self.address = address
        self.timer = timer
        self.requests = 0


class SocketGuard:
    """Sits between Socket.IO and engine.io, which owns the connections."""

    # An agent opens its connection and signs in right away, and so does the
    # browser. Ten seconds also covers a slow link or a busy panel.
    GRACE_SECONDS = 10
    # The poll in progress plus the upgrade to a websocket.
    REQUESTS_PER_CONNECTION = 2

    def __init__(self, server, app):
        self._server = server
        self._eio = server.eio
        self._lock = threading.Lock()
        self._waiting = {}  # engine.io sid -> _Waiting
        self.total = share_of_threads(20)
        self.per_address = max(2, self.total // 2)
        self._fix_address = None
        if app.config.get('TRUST_PROXY_HEADERS'):
            # Socket.IO wraps the app from the outside, so the ProxyFix around
            # Flask never runs for it and every client looked like nginx.
            self._fix_address = ProxyFix(
                lambda environ, start_response: None,
                x_for=app.config.get('TRUSTED_PROXY_HOPS', 1),
                x_proto=1, x_host=0, x_port=0)

        self._inner_connect = self._eio.handlers['connect']
        self._inner_disconnect = self._eio.handlers['disconnect']
        self._inner_request = self._eio.handle_request
        self._eio.on('connect', self._on_connect)
        self._eio.on('disconnect', self._on_disconnect)
        self._eio.handle_request = self._handle_request
        self._close_websockets_at_once()

    def _close_websockets_at_once(self):
        """Closing a websocket marks it closed but leaves the threads that read it
        asleep until the other side answers, which a hostile client never does."""
        websocket = self._eio._async.get('websocket')
        if websocket is None:
            return

        class PromptlyClosed(websocket):
            def close(self):
                super().close()
                self.ws.event.set()  # the request thread
                try:
                    # The library's own reader. What was sent before still arrives.
                    self.ws.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # already gone

        self._eio._async = dict(self._eio._async, websocket=PromptlyClosed)

    # -- engine.io side ------------------------------------------------------

    def _handle_request(self, environ, start_response):
        if self._fix_address is not None:
            self._fix_address(environ, start_response)
        sid = (parse_qs(environ.get('QUERY_STRING', '')).get('sid') or [None])[0]
        with self._lock:
            waiting = self._waiting.get(sid)
            refused = (waiting is not None
                       and waiting.requests >= self.REQUESTS_PER_CONNECTION)
            if waiting is not None and not refused:
                waiting.requests += 1
        if refused:
            start_response('429 Too Many Requests', [
                ('Content-Type', 'text/plain'), ('Retry-After', '5')])
            return [b'Too many requests on this connection']
        try:
            return self._inner_request(environ, start_response)
        finally:
            if waiting is not None:
                with self._lock:
                    waiting.requests -= 1

    def _on_connect(self, eio_sid, environ):
        address = environ.get('REMOTE_ADDR') or ''
        with self._lock:
            same = sum(w.address == address for w in self._waiting.values())
            # Without a trusted proxy header everyone behind nginx shares the
            # loopback address, so only the total applies there.
            if (len(self._waiting) >= self.total
                    or (same >= self.per_address and not _is_loopback(address))):
                return 'Too many connections are waiting to sign in'
            timer = threading.Timer(self.GRACE_SECONDS, self._expire, [eio_sid])
            timer.daemon = True
            self._waiting[eio_sid] = _Waiting(address, timer)
        timer.start()
        return self._inner_connect(eio_sid, environ)

    def _on_disconnect(self, eio_sid, *args):
        self._forget(eio_sid)
        return self._inner_disconnect(eio_sid, *args)

    def _forget(self, eio_sid):
        with self._lock:
            waiting = self._waiting.pop(eio_sid, None)
        if waiting is not None:
            waiting.timer.cancel()
        return waiting

    def _expire(self, eio_sid):
        if self._forget(eio_sid) is not None:
            logger.info('Closing a connection that did not sign in')
            self._close(eio_sid)

    def _close(self, eio_sid):
        connection = self._eio.sockets.get(eio_sid)
        if connection is None:
            return
        # wait=False: nothing may be reading, and the queue would never drain.
        connection.close(wait=False)
        self._eio.sockets.pop(eio_sid, None)

    # -- Socket.IO side ------------------------------------------------------

    def signed_in(self, sid, namespace):
        self._forget(self._server.manager.eio_sid_from_sid(sid, namespace))

    def hang_up(self, sid, namespace):
        self._close(self._server.manager.eio_sid_from_sid(sid, namespace))


def install(socketio):
    """Guard *socketio* once app.sockets.init_socketio has set it up."""
    global _guard
    _guard = SocketGuard(socketio.server, socketio._security_app)
    return _guard


def signed_in(sid, namespace='/'):
    """The connection behind *sid* proved who it is: stop timing it."""
    if _guard is not None:
        _guard.signed_in(sid, namespace)


def hang_up(sid, namespace='/'):
    """Close the whole connection behind *sid* once queued messages are sent.
    Leaving a namespace alone keeps the connection, and its thread, open."""
    if _guard is not None:
        _guard.hang_up(sid, namespace)
