"""Persistent HTTP/HTTPS Keep-Alive connection pool + gzip inflation for inter-node calls."""

import gzip
import http.client
import queue
import ssl
import threading
from urllib.parse import urlparse


class _HostPool:
    def __init__(self, scheme, host, port, maxsize=6):
        self.scheme = scheme
        self.host = host
        self.port = port
        self._q = queue.LifoQueue(maxsize=maxsize)

    def acquire(self, timeout):
        while True:
            try:
                conn = self._q.get_nowait()
            except queue.Empty:
                if self.scheme == "https":
                    return http.client.HTTPSConnection(
                        self.host, self.port, timeout=timeout, context=ssl.create_default_context()
                    )
                return http.client.HTTPConnection(self.host, self.port, timeout=timeout)
            # Reuse cached connection if socket looks open; update timeout on live socket.
            if conn.sock is not None:
                try:
                    conn.timeout = timeout
                    conn.sock.settimeout(timeout)
                    return conn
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


def _single_attempt(pool, path_qs, method, body, timeout, req_headers):
    conn = pool.acquire(timeout)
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

    Returns (status: int, raw_bytes: bytes, content_type: str).
    """
    u = urlparse(url)
    scheme = (u.scheme or "http").lower()
    host = u.hostname
    if not host:
        raise ValueError(f"无效节点 URL: {url}")
    port = u.port or (443 if scheme == "https" else 80)
    path_qs = (u.path or "/") + ("?" + u.query if u.query else "")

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
        st, raw, ct, _ = _single_attempt(pool, path_qs, m, body, timeout, req_headers)
        return st, raw, ct
    except (http.client.HTTPException, ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
        if not allow_retry:
            raise
        # Kept-alive socket might have been closed by peer; open a fresh one once.
        st, raw, ct, _ = _single_attempt(pool, path_qs, m, body, timeout, req_headers)
        return st, raw, ct
