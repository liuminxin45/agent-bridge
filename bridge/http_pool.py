"""Persistent HTTP/HTTPS Keep-Alive connection pool + gzip inflation for inter-node calls."""

import gzip
import http.client
import queue
import select
import socket
import ssl
import threading
import time
from urllib.parse import urlparse

_POOL_IDLE_MAX_SEC = 25.0
_STALE_CONN_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
)


def _is_pooled_socket_alive(sock):
    """Return False if an idle keep-alive socket is closed, peer-FIN'd, or has unexpected data."""
    if sock is None:
        return False
    try:
        if sock.fileno() < 0:
            return False
        if isinstance(sock, ssl.SSLSocket) and sock.pending() > 0:
            return False
        rd, _, err = select.select([sock], [], [sock], 0)
        return not rd and not err
    except (OSError, ValueError):
        return False


class _HostPool:
    def __init__(self, scheme, host, port, maxsize=6):
        self.scheme = scheme
        self.host = host
        self.port = port
        self._q = queue.LifoQueue(maxsize=maxsize)

    def _new_conn(self, connect_timeout, read_timeout):
        if self.scheme == "https":
            conn = http.client.HTTPSConnection(
                self.host, self.port, timeout=connect_timeout, context=ssl.create_default_context()
            )
        else:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=connect_timeout)
        try:
            conn.connect()
            conn.timeout = read_timeout
            if conn.sock is not None:
                try:
                    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
                conn.sock.settimeout(read_timeout)
            return conn
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            raise

    def acquire(self, connect_timeout, read_timeout, fresh=False):
        if fresh:
            return self._new_conn(connect_timeout, read_timeout), False
        now = time.monotonic()
        while True:
            try:
                conn = self._q.get_nowait()
            except queue.Empty:
                return self._new_conn(connect_timeout, read_timeout), False
            # Reuse cached connection if socket is alive and within idle cap; update timeout.
            sock = getattr(conn, "sock", None)
            idle_age = now - float(getattr(conn, "_ab_released_at", 0.0))
            if sock is not None and idle_age <= _POOL_IDLE_MAX_SEC and _is_pooled_socket_alive(sock):
                try:
                    conn.timeout = read_timeout
                    sock.settimeout(read_timeout)
                    return conn, True
                except OSError:
                    try:
                        conn.close()
                    except Exception:
                        pass
            else:
                try:
                    conn.close()
                except Exception:
                    pass

    def release(self, conn):
        if conn is None:
            return
        if not _is_pooled_socket_alive(getattr(conn, "sock", None)):
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            conn._ab_released_at = time.monotonic()
        except Exception:
            pass
        try:
            self._q.put_nowait(conn)
        except queue.Full:
            try:
                conn.close()
            except Exception:
                pass


_POOLS_LOCK = threading.Lock()
_POOLS = {}


def _get_pool(scheme, host, port):
    key = (scheme, host.lower(), int(port))
    with _POOLS_LOCK:
        p = _POOLS.get(key)
        if p is None:
            p = _HostPool(scheme, host, int(port))
            _POOLS[key] = p
        return p


def _single_attempt(pool, path_qs, method, body, connect_timeout, read_timeout, req_headers, fresh=False):
    conn, was_reused = pool.acquire(connect_timeout, read_timeout, fresh=fresh)
    reusable = False
    try:
        conn.request(method, path_qs, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        status = int(resp.status)
        ct = resp.getheader("Content-Type", "application/json; charset=utf-8")
        enc = (resp.getheader("Content-Encoding") or "").lower()
        conn_hdr = (resp.getheader("Connection") or "").lower()
        if "gzip" in enc and raw:
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        reusable = (conn_hdr != "close") and (not resp.will_close)
        return status, raw, ct, reusable
    except Exception as exc:
        try:
            exc._ab_was_reused = was_reused
        except Exception:
            pass
        raise
    finally:
        if reusable:
            pool.release(conn)
        else:
            try:
                conn.close()
            except Exception:
                pass


def pool_request(url, method="GET", body=None, timeout=15, content_type="application/json", headers=None, allow_retry=None):
    """Send direct HTTP request bypassing system HTTP_PROXY using persistent Keep-Alive sockets.

    Accepts scalar timeout or (connect_timeout, read_timeout) tuple.
    Returns (status: int, raw_bytes: bytes, content_type: str).
    """
    u = urlparse(url)
    scheme = (u.scheme or "http").lower()
    host = u.hostname
    if not host:
        raise ValueError(f"无效节点 URL: {url}")
    port = u.port or (443 if scheme == "https" else 80)
    path_qs = (u.path or "/") + ("?" + u.query if u.query else "")

    if isinstance(timeout, (tuple, list)) and len(timeout) == 2:
        connect_timeout, read_timeout = float(timeout[0]), float(timeout[1])
    else:
        read_timeout = float(timeout)
        connect_timeout = min(read_timeout, 5.0)

    req_headers = {
        "Host": u.netloc,
        "Connection": "keep-alive",
        "Accept-Encoding": "gzip, identity",
        "User-Agent": "AgentBridge/3.0",
    }
    if content_type:
        req_headers["Content-Type"] = content_type
    if body is not None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        req_headers["Content-Length"] = str(len(body))
    if headers:
        req_headers.update(headers)

    pool = _get_pool(scheme, host, port)
    m = (method or "GET").upper()
    if allow_retry is None:
        allow_retry = m in ("GET", "HEAD", "OPTIONS")

    try:
        st, raw, ct, _ = _single_attempt(pool, path_qs, m, body, connect_timeout, read_timeout, req_headers)
        return st, raw, ct
    except (http.client.HTTPException, ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError) as err:
        was_reused = bool(getattr(err, "_ab_was_reused", False))
        should_retry = (
            (allow_retry and (was_reused or not isinstance(err, TimeoutError)))
            or (was_reused and not isinstance(err, TimeoutError) and isinstance(err, _STALE_CONN_ERRORS))
        )
        if not should_retry:
            raise
        # Kept-alive socket might have been closed by peer; force a brand-new connection once.
        st, raw, ct, _ = _single_attempt(pool, path_qs, m, body, connect_timeout, read_timeout, req_headers, fresh=True)
        return st, raw, ct
