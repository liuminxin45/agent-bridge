"""Tailscale Web Mount store and Scheme A subpath reverse-proxy engine (stdlib-only).

Supports:
- Persistent bookmark/mount config in ``data/web_mounts.json`` via atomic WAL I/O.
- Dynamic Windows system proxy discovery (registry ProxyEnable/ProxyOverride + env)
  and direct bypass for loopback / ProxyOverride targets.
- HTTP, HTTPS CONNECT, and SOCKS5 (RFC 1928/1929 with remote DNS) upstream tunneling.
- Streaming zero-buffering pass-through (SSE, chunked, Range, binary) via ``read1``.
- HTML/CSS/Redirect/Set-Cookie rewriting + inline JS runtime shim for SPA compatibility.
- Bidirectional raw WebSocket tunneling and 1-hop remote node relay (``/n/<nid>/p/...``).
"""

import base64
import copy
import gzip
import http.client
import json
import os
import queue
import re
import select
import socket
import ssl
import struct
import subprocess
import threading
import time
import urllib.request
from urllib.parse import unquote, urljoin, urlparse, urlsplit
import uuid
import zlib

from .diag_log import diag_log
from .node_routes import TARGET_HEADER
from .wal import atomic_json_save, safe_json_load

_MOUNT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_RESERVED_IDS = {"_x", "all", "test"}
_PREFIX_HDR_RE = re.compile(r"^/(?:n/[A-Za-z0-9._-]+/)?p/[a-z0-9][a-z0-9_-]{0,47}$")
_PROXY_PATH_RE = re.compile(
    r"^/p(?:/([a-zA-Z0-9_-]+)(?:/_x/(https?)/([^/]+))?(/.*)?)?$"
)
_REMOTE_PROXY_PATH_RE = re.compile(r"^/n/([^/]+)/p(?:/(.*))?$")
_REFERER_PROXY_RE = re.compile(
    r"^(?:/n/([^/]+))?/p/([a-zA-Z0-9_-]+)(?:/_x/(https?)/([^/]+))?(?:/.*)?$"
)

_MAX_REWRITE_BYTES = 10 * 1024 * 1024
_MAX_REQ_BODY_BYTES = 64 * 1024 * 1024
_POOL_IDLE_MAX_SEC = 25.0
_LOOPBACK_POOL_IDLE_MAX_SEC = 4.0

_HOP_BY_HOP = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
})

_STRIP_RESP_HEADERS = _HOP_BY_HOP | frozenset({
    "content-encoding",
    "content-length",
    "x-frame-options",
    "content-security-policy",
    "content-security-policy-report-only",
    "cross-origin-embedder-policy",
    "cross-origin-opener-policy",
    "cross-origin-resource-policy",
    "strict-transport-security",
    "referrer-policy",
})

_PASS_STRIP_HEADERS = _HOP_BY_HOP | frozenset({
    "x-frame-options",
    "content-security-policy",
    "content-security-policy-report-only",
    "cross-origin-embedder-policy",
    "cross-origin-opener-policy",
    "cross-origin-resource-policy",
    "strict-transport-security",
    "referrer-policy",
})

_HTML_REWRITE_ATTRS = frozenset({
    "href",
    "src",
    "action",
    "poster",
    "formaction",
    "data-src",
    "data-href",
    "background",
})

_HTML_TOKEN_RE = re.compile(
    r"<!--[\s\S]*?-->"
    r"|<script\b(?:\"[^\"]*\"|'[^']*'|[^'\">])*>"
    r"[\s\S]*?</script\s*>"
    r"|<style\b(?:\"[^\"]*\"|'[^']*'|[^'\">])*>"
    r"[\s\S]*?</style\s*>"
    r"|<(?:\"[^\"]*\"|'[^']*'|[^'\">])+>",
    re.IGNORECASE,
)

_OPEN_TAG_NAME_RE = re.compile(r"^<\s*(/?)\s*([a-zA-Z0-9:-]+)")
_ATTR_RE = re.compile(
    r"""([a-zA-Z_:][a-zA-Z0-9_.:-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?"""
)
_HEAD_INSERT_RE = re.compile(r"(<head\b(?:\"[^\"]*\"|'[^']*'|[^'\">])*>)", re.IGNORECASE)
_HTML_INSERT_RE = re.compile(r"(<html\b(?:\"[^\"]*\"|'[^']*'|[^'\">])*>)", re.IGNORECASE)
_DOCTYPE_INSERT_RE = re.compile(r"(<!doctype\b[^>]*>)", re.IGNORECASE)
_CHARSET_META_RE = re.compile(
    br"""<meta\b[^>]*?(?:charset\s*=\s*["']?\s*([a-zA-Z0-9_-]+)|content\s*=\s*["'][^"']*charset=([a-zA-Z0-9_-]+))""",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(r"<title\b[^>]*>([\s\S]*?)</title>", re.IGNORECASE)
_CSS_URL_RE = re.compile(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)"'\s]+))\s*\)""", re.IGNORECASE)
_CSS_IMPORT_RE = re.compile(r"""(@import\s+)(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
_META_REFRESH_RE = re.compile(r"^(\s*\d+\s*;\s*url\s*=\s*)(['\"]?)(.+?)\2(\s*)$", re.IGNORECASE)


# ---------- URL & Mount Config Normalization ----------

def normalize_mount_url(raw_url):
    """Validate and normalize a target webpage URL."""
    s = str(raw_url or "").strip()
    if not s:
        raise ValueError("目标网页地址不能为空")
    if "://" not in s:
        s = "http://" + s
    u = urlsplit(s)
    scheme = (u.scheme or "").lower()
    if scheme not in ("http", "https") or not u.hostname:
        raise ValueError("网页地址必须以 http:// 或 https:// 开头并包含有效主机名")
    path = u.path or "/"
    out = f"{scheme}://{u.netloc}{path}"
    if u.query:
        out += "?" + u.query
    if u.fragment:
        out += "#" + u.fragment
    return out


def split_mount_url(url):
    """Return (scheme, netloc, entry_path) from a normalized mount URL."""
    u = urlsplit(url)
    scheme = (u.scheme or "http").lower()
    netloc = u.netloc
    entry = (u.path or "/") + ("?" + u.query if u.query else "") + ("#" + u.fragment if u.fragment else "")
    return scheme, netloc, entry


def _norm_host_key(scheme, netloc):
    """Normalize host:port by stripping default port for scheme comparison."""
    s = (scheme or "http").lower()
    if s in ("ws", "wss"):
        s = "http" if s == "ws" else "https"
    u = urlsplit(f"{s}://{netloc}")
    host = (u.hostname or "").lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = u.port
    if (s == "http" and port == 80) or (s == "https" and port == 443) or port is None:
        return s, host
    return s, f"{host}:{port}"


def _normalize_open_mode(raw, default="direct"):
    val = str(raw or "").strip().lower()
    if val == "proxy":
        return "proxy"
    if val == "direct":
        return "direct"
    return "proxy" if default == "proxy" else "direct"


def _is_loopback_host(host):
    h = str(host or "").strip().lower().strip("[]")
    return h in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or h.startswith("127.")


def _slugify_mount_id(name, raw_url):
    u = urlsplit(raw_url)
    src = str(name or "").strip() or (u.hostname or "app")
    parts = re.findall(r"[a-z0-9]+", src.lower())
    slug = "-".join(parts)[:28].strip("-_")
    if not slug:
        host_parts = re.findall(r"[a-z0-9]+", (u.hostname or "").lower())
        slug = "-".join(host_parts)[:24].strip("-_")
    if not slug or slug in _RESERVED_IDS:
        slug = "app-" + uuid.uuid4().hex[:6]
    return slug


class WebMountStore:
    """Thread-safe CRUD store for mounted webpages persisted to data/web_mounts.json."""

    def __init__(self, base_dir):
        self.base_dir = base_dir
        self.path = os.path.join(base_dir, "data", "web_mounts.json")
        self._lock = threading.RLock()
        self._mounts = []
        self._by_id = {}
        self._load()

    def _load(self):
        raw = safe_json_load(self.path, default={"version": 1, "mounts": []})
        items = raw.get("mounts") if isinstance(raw, dict) else []
        cleaned = []
        by_id = {}
        if isinstance(items, list):
            for it in items:
                if not isinstance(it, dict):
                    continue
                mid = str(it.get("id") or "").strip().lower()
                if not mid or mid in _RESERVED_IDS or not _MOUNT_ID_RE.match(mid) or mid in by_id:
                    continue
                try:
                    url = normalize_mount_url(it.get("url"))
                except Exception:
                    continue
                entry = {
                    "id": mid,
                    "name": str(it.get("name") or "").strip()[:80] or (urlsplit(url).hostname or mid),
                    "url": url,
                    "group": str(it.get("group") or "").strip()[:40],
                    "openMode": _normalize_open_mode(it.get("openMode"), "direct"),
                    "useSystemProxy": bool(it.get("useSystemProxy", True)),
                    "proxyExternal": bool(it.get("proxyExternal", True)),
                    "insecureTls": bool(it.get("insecureTls", True)),
                    "createdMs": int(it.get("createdMs") or 0),
                    "updatedMs": int(it.get("updatedMs") or 0),
                }
                cleaned.append(entry)
                by_id[mid] = entry
        with self._lock:
            self._mounts = cleaned
            self._by_id = by_id

    def _save_unlocked(self):
        atomic_json_save(self.path, {"version": 1, "mounts": self._mounts})

    def list_mounts(self):
        with self._lock:
            return copy.deepcopy(self._mounts)

    def get_mount(self, mid):
        key = str(mid or "").strip().lower()
        with self._lock:
            m = self._by_id.get(key)
            return copy.deepcopy(m) if m else None

    def create_mount(self, data):
        if not isinstance(data, dict):
            raise ValueError("无效的请求数据")
        url = normalize_mount_url(data.get("url"))
        u = urlsplit(url)
        name = str(data.get("name") or "").strip()[:80] or (u.hostname or "未命名网页")
        group = str(data.get("group") or "").strip()[:40]
        raw_id = str(data.get("id") or "").strip().lower()
        with self._lock:
            if raw_id:
                if raw_id in _RESERVED_IDS or not _MOUNT_ID_RE.match(raw_id):
                    raise ValueError("路径标识仅支持小写字母、数字、- 和 _，且不能为保留字")
                if raw_id in self._by_id:
                    raise ValueError(f"路径标识 {raw_id} 已存在")
                mid = raw_id
            else:
                base = _slugify_mount_id(name, url)
                mid = base
                idx = 2
                while mid in self._by_id or mid in _RESERVED_IDS:
                    suffix = f"-{idx}"
                    mid = base[: 48 - len(suffix)] + suffix
                    idx += 1
            now_ms = int(time.time() * 1000)
            entry = {
                "id": mid,
                "name": name,
                "url": url,
                "group": group,
                "openMode": _normalize_open_mode(data.get("openMode"), "direct"),
                "useSystemProxy": bool(data.get("useSystemProxy", True)),
                "proxyExternal": bool(data.get("proxyExternal", True)),
                "insecureTls": bool(data.get("insecureTls", False)),
                "createdMs": now_ms,
                "updatedMs": now_ms,
            }
            self._mounts.append(entry)
            self._by_id[mid] = entry
            self._save_unlocked()
            return copy.deepcopy(entry)

    def update_mount(self, mid, data):
        if not isinstance(data, dict):
            raise ValueError("无效的请求数据")
        key = str(mid or "").strip().lower()
        with self._lock:
            entry = self._by_id.get(key)
            if not entry:
                raise ValueError(f"未找到挂载网页: {mid}")
            if "url" in data and str(data.get("url") or "").strip():
                entry["url"] = normalize_mount_url(data.get("url"))
            if "name" in data:
                nm = str(data.get("name") or "").strip()[:80]
                if nm:
                    entry["name"] = nm
            if "group" in data:
                entry["group"] = str(data.get("group") or "").strip()[:40]
            if "openMode" in data:
                entry["openMode"] = _normalize_open_mode(data.get("openMode"), entry.get("openMode", "direct"))
            if "useSystemProxy" in data:
                entry["useSystemProxy"] = bool(data.get("useSystemProxy"))
            if "proxyExternal" in data:
                entry["proxyExternal"] = bool(data.get("proxyExternal"))
            if "insecureTls" in data:
                entry["insecureTls"] = bool(data.get("insecureTls"))
            entry["updatedMs"] = int(time.time() * 1000)
            self._save_unlocked()
            return copy.deepcopy(entry)

    def delete_mount(self, mid):
        key = str(mid or "").strip().lower()
        with self._lock:
            entry = self._by_id.pop(key, None)
            if not entry:
                raise ValueError(f"未找到挂载网页: {mid}")
            self._mounts = [m for m in self._mounts if m["id"] != key]
            self._save_unlocked()
            return True


_MOUNT_STORES_LOCK = threading.Lock()
_MOUNT_STORES = {}


def get_web_mount_store(base_dir):
    key = os.path.abspath(base_dir)
    with _MOUNT_STORES_LOCK:
        st = _MOUNT_STORES.get(key)
        if st is None:
            st = WebMountStore(key)
            _MOUNT_STORES[key] = st
        return st


# ---------- Dynamic System Proxy Resolution & Tunneling ----------

def _is_loopback_host(host):
    h = (host or "").strip("[]").lower()
    return h in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or h.endswith(".localhost")


def _normalize_proxy_url(raw):
    s = str(raw or "").strip()
    if not s:
        return None
    if "://" not in s:
        s = "http://" + s
    u = urlsplit(s)
    if not u.hostname:
        return None
    return s


def resolve_proxy_for_url(target_url, use_system_proxy=True):
    """Resolve effective system proxy URL for ``target_url`` dynamically.

    On Windows, reads live WinINet registry proxy & ProxyOverride first so that
    local/LAN bypass rules (192.168.*, 10.*, <local>) are honored even when a
    limited NO_PROXY env var exists. Falls back to environment proxy variables.
    """
    if not use_system_proxy:
        return None
    u = urlsplit(target_url)
    scheme = (u.scheme or "http").lower()
    if scheme == "ws":
        scheme = "http"
    elif scheme == "wss":
        scheme = "https"
    host = (u.hostname or "").strip("[]")
    if not host or _is_loopback_host(host):
        return None

    host_with_port = f"{host}:{u.port}" if u.port else host

    if os.name == "nt":
        try:
            reg = urllib.request.getproxies_registry()
        except Exception:
            reg = {}
        if reg:
            try:
                if urllib.request.proxy_bypass_registry(host_with_port) or urllib.request.proxy_bypass_registry(host):
                    return None
            except Exception:
                pass
            raw = reg.get(scheme) or reg.get("https" if scheme == "http" else "http") or reg.get("socks") or reg.get("all")
            p = _normalize_proxy_url(raw)
            if p:
                return p

    try:
        env = urllib.request.getproxies_environment()
    except Exception:
        env = {}
    if env:
        try:
            if urllib.request.proxy_bypass_environment(host_with_port) or urllib.request.proxy_bypass_environment(host):
                return None
        except Exception:
            pass
        raw = env.get(scheme) or env.get("https" if scheme == "http" else "http") or env.get("socks") or env.get("all")
        p = _normalize_proxy_url(raw)
        if p:
            return p
    return None


def _proxy_auth_header(proxy_url):
    u = urlsplit(proxy_url)
    if u.username is None:
        return None
    user = unquote(u.username or "")
    pwd = unquote(u.password or "")
    tok = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
    return f"Basic {tok}"


def _make_ssl_ctx(insecure_tls=True):
    if insecure_tls:
        ctx = ssl._create_unverified_context()
    else:
        ctx = ssl.create_default_context()
    return ctx


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("socket closed prematurely")
        buf.extend(chunk)
    return bytes(buf)


def _open_socks5_socket(proxy_url, target_host, target_port, timeout=15):
    """Establish a TCP tunnel through a SOCKS5 proxy (RFC 1928 / 1929, remote DNS)."""
    pu = urlsplit(proxy_url)
    phost = pu.hostname
    pport = pu.port or 1080
    sock = socket.create_connection((phost, pport), timeout=timeout)
    try:
        has_auth = pu.username is not None
        if has_auth:
            sock.sendall(b"\x05\x02\x00\x02")
        else:
            sock.sendall(b"\x05\x01\x00")
        ver, method = _recv_exact(sock, 2)
        if ver != 5:
            raise OSError(f"无效 SOCKS5 握手版本: {ver}")
        if method == 0x02:
            if not has_auth:
                raise OSError("SOCKS5 代理需要用户名/密码认证")
            ub = unquote(pu.username or "").encode("utf-8")[:255]
            pb = unquote(pu.password or "").encode("utf-8")[:255]
            sock.sendall(bytes([1, len(ub)]) + ub + bytes([len(pb)]) + pb)
            aver, ast = _recv_exact(sock, 2)
            if aver != 1 or ast != 0:
                raise OSError("SOCKS5 认证失败")
        elif method != 0x00:
            raise OSError(f"不支持的 SOCKS5 认证方式: {method}")

        host_clean = target_host.strip("[]")
        addr_part = None
        try:
            addr_part = b"\x01" + socket.inet_aton(host_clean)
        except OSError:
            try:
                addr_part = b"\x04" + socket.inet_pton(socket.AF_INET6, host_clean)
            except OSError:
                hb = host_clean.encode("idna")[:255]
                addr_part = bytes([3, len(hb)]) + hb

        sock.sendall(b"\x05\x01\x00" + addr_part + struct.pack("!H", int(target_port)))
        rep_hdr = _recv_exact(sock, 4)
        if rep_hdr[0] != 5 or rep_hdr[1] != 0:
            raise OSError(f"SOCKS5 CONNECT 失败 (code={rep_hdr[1]})")
        atyp = rep_hdr[3]
        if atyp == 1:
            _recv_exact(sock, 6)
        elif atyp == 3:
            ln = _recv_exact(sock, 1)[0]
            _recv_exact(sock, ln + 2)
        elif atyp == 4:
            _recv_exact(sock, 18)
        else:
            raise OSError(f"未知 SOCKS5 ATYP: {atyp}")
        return sock
    except Exception:
        try:
            sock.close()
        except Exception:
            pass
        raise


def _open_http_connect_socket(proxy_url, target_host, target_port, timeout=15):
    """Establish an HTTP CONNECT tunnel through an HTTP/HTTPS proxy."""
    pu = urlsplit(proxy_url)
    pscheme = (pu.scheme or "http").lower()
    phost = pu.hostname
    pport = pu.port or (443 if pscheme == "https" else 8080)
    raw_sock = socket.create_connection((phost, pport), timeout=timeout)
    sock = raw_sock
    try:
        if pscheme == "https":
            sock = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=phost)
        h_disp = f"[{target_host}]" if ":" in target_host and not target_host.startswith("[") else target_host
        lines = [
            f"CONNECT {h_disp}:{int(target_port)} HTTP/1.1",
            f"Host: {h_disp}:{int(target_port)}",
        ]
        auth = _proxy_auth_header(proxy_url)
        if auth:
            lines.append(f"Proxy-Authorization: {auth}")
        lines.append("Proxy-Connection: keep-alive")
        lines.append("")
        lines.append("")
        sock.sendall("\r\n".join(lines).encode("latin-1"))

        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise EOFError("代理 CONNECT 意外断开")
            buf.extend(chunk)
            if len(buf) > 32768:
                raise OSError("代理 CONNECT 响应头过长")
        head = bytes(buf).split(b"\r\n\r\n", 1)[0].decode("latin-1", "replace")
        status_line = head.split("\r\n", 1)[0]
        parts = status_line.split(None, 2)
        code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        if code < 200 or code >= 300:
            raise OSError(f"代理 CONNECT 被拒绝: {status_line}")
        return sock
    except Exception:
        try:
            sock.close()
        except Exception:
            pass
        raise


def _open_upstream_socket(scheme, host, port, proxy_url=None, insecure_tls=True, timeout=15):
    """Open a raw (optionally TLS-wrapped) socket directly or through HTTP/SOCKS5 proxy."""
    s_low = (scheme or "http").lower()
    host_clean = (host or "").strip("[]")

    def _dial_tcp(px):
        if not px:
            return socket.create_connection((host_clean, int(port)), timeout=timeout)
        ps = (urlsplit(px).scheme or "http").lower()
        if ps in ("socks5", "socks5h", "socks"):
            return _open_socks5_socket(px, host_clean, int(port), timeout=timeout)
        return _open_http_connect_socket(px, host_clean, int(port), timeout=timeout)

    try:
        sock = _dial_tcp(proxy_url)
    except ConnectionRefusedError:
        if not proxy_url:
            raise
        sock = _dial_tcp(None)

    if s_low in ("https", "wss"):
        try:
            ctx = _make_ssl_ctx(insecure_tls=insecure_tls)
            return ctx.wrap_socket(sock, server_hostname=host_clean)
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise
    return sock


# ---------- Keep-Alive Upstream HTTP Pool ----------

def _set_tcp_nodelay(sock):
    if sock is None:
        return
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


class _FastHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        _set_tcp_nodelay(self.sock)


class _FastHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        super().connect()
        _set_tcp_nodelay(self.sock)


class _SocksHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, proxy_url, timeout=15):
        super().__init__(host, port=port, timeout=timeout)
        self._proxy_url = proxy_url

    def connect(self):
        self.sock = _open_socks5_socket(self._proxy_url, self.host, self.port, timeout=self.timeout)
        _set_tcp_nodelay(self.sock)


class _SocksHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, proxy_url, context=None, timeout=15):
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._proxy_url = proxy_url

    def connect(self):
        sock = _open_socks5_socket(self._proxy_url, self.host, self.port, timeout=self.timeout)
        _set_tcp_nodelay(sock)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise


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


def _format_upstream_err(scheme, exc):
    """Format upstream connection errors with actionable hints for common mismatches."""
    msg = str(exc)
    if (scheme or "").lower() == "https" and "WRONG_VERSION_NUMBER" in msg:
        return f"{msg}（提示：目标端口可能运行的是 HTTP 而非 HTTPS，请尝试改用 http://）"
    return msg


class _UpstreamHostPool:
    def __init__(self, scheme, host, port, proxy_url, insecure_tls, maxsize=8):
        self.scheme = scheme
        self.host = host
        self.port = int(port)
        self.proxy_url = proxy_url or ""
        self.insecure_tls = bool(insecure_tls)
        self._idle_max_sec = _LOOPBACK_POOL_IDLE_MAX_SEC if _is_loopback_host(host) else _POOL_IDLE_MAX_SEC
        self._q = queue.LifoQueue(maxsize=maxsize)

    def _new_conn(self, timeout):
        px = self.proxy_url
        tls_ctx = _make_ssl_ctx(self.insecure_tls) if self.scheme == "https" else None
        if not px:
            if self.scheme == "https":
                return _FastHTTPSConnection(self.host, self.port, timeout=timeout, context=tls_ctx)
            return _FastHTTPConnection(self.host, self.port, timeout=timeout)

        pu = urlsplit(px)
        ps = (pu.scheme or "http").lower()
        if ps in ("socks5", "socks5h", "socks"):
            if self.scheme == "https":
                return _SocksHTTPSConnection(self.host, self.port, px, context=tls_ctx, timeout=timeout)
            return _SocksHTTPConnection(self.host, self.port, px, timeout=timeout)

        phost = pu.hostname
        pport = pu.port or (443 if ps == "https" else 8080)
        if ps == "https":
            conn = _FastHTTPSConnection(phost, pport, timeout=timeout, context=_make_ssl_ctx(False))
        else:
            conn = _FastHTTPConnection(phost, pport, timeout=timeout)
        if self.scheme == "https":
            auth = _proxy_auth_header(px)
            hdrs = {"Proxy-Authorization": auth} if auth else None
            conn.set_tunnel(self.host, self.port, headers=hdrs)
        return conn

    def acquire(self, timeout, fresh=False):
        if fresh:
            return self._new_conn(timeout), False
        now = time.monotonic()
        while True:
            try:
                conn = self._q.get_nowait()
            except queue.Empty:
                return self._new_conn(timeout), False
            pending_resp = getattr(conn, "_HTTPConnection__response", None)
            idle_age = now - float(getattr(conn, "_ab_released_at", 0.0))
            sock = getattr(conn, "sock", None)
            if (
                (pending_resp is None or pending_resp.isclosed())
                and idle_age <= self._idle_max_sec
                and _is_pooled_socket_alive(sock)
            ):
                try:
                    conn.timeout = timeout
                    sock.settimeout(timeout)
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


_UPSTREAM_POOLS_LOCK = threading.Lock()
_UPSTREAM_POOLS = {}


def _get_upstream_pool(scheme, host, port, proxy_url, insecure_tls):
    key = ((scheme or "http").lower(), (host or "").lower(), int(port), proxy_url or "", bool(insecure_tls))
    with _UPSTREAM_POOLS_LOCK:
        p = _UPSTREAM_POOLS.get(key)
        if p is None:
            p = _UpstreamHostPool(*key)
            _UPSTREAM_POOLS[key] = p
        return p


def _finish_pool_conn(pool, conn, resp, reusable):
    """Close HTTPResponse wrapper so keep-alive connections become Idle before pooling."""
    if reusable:
        try:
            resp.close()
            if resp.isclosed() and getattr(conn, "sock", None) is not None:
                pool.release(conn)
                return
        except Exception:
            pass
    try:
        resp.close()
    except Exception:
        pass
    try:
        conn.close()
    except Exception:
        pass


def _upstream_open(scheme, netloc, path_qs, method, req_headers, body, proxy_url, insecure_tls, timeout):
    """Send an HTTP request via the upstream pool with proxy-refusal & stale-socket fallback.

    Returns ``(pool, conn, resp, effective_proxy_url)``.
    Caller MUST call ``pool.release(conn)`` after draining ``resp`` cleanly, or ``conn.close()``.
    """
    u = urlsplit(f"{scheme}://{netloc}")
    host = (u.hostname or "").strip("[]")
    port = u.port or (443 if scheme == "https" else 80)

    def _try_once(px, allow_stale_retry):
        pool = _get_upstream_pool(scheme, host, port, px, insecure_tls)
        px_scheme = (urlsplit(px).scheme or "http").lower() if px else ""
        use_abs_form = bool(px and scheme == "http" and px_scheme in ("http", "https"))
        req_target = f"http://{netloc}{path_qs}" if use_abs_form else path_qs
        hdrs = dict(req_headers)
        if use_abs_form:
            auth = _proxy_auth_header(px)
            if auth:
                hdrs["Proxy-Authorization"] = auth

        conn, reused = pool.acquire(timeout)
        try:
            conn.request(method, req_target, body=body, headers=hdrs)
            resp = conn.getresponse()
            return pool, conn, resp
        except (http.client.HTTPException, ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError) as exc:
            try:
                conn.close()
            except Exception:
                pass
            if reused and allow_stale_retry and not isinstance(exc, TimeoutError):
                # Dial a brand-new connection; never re-acquire from the same stale pool.
                conn2, _ = pool.acquire(timeout, fresh=True)
                try:
                    conn2.request(method, req_target, body=body, headers=hdrs)
                    resp2 = conn2.getresponse()
                    return pool, conn2, resp2
                except Exception:
                    try:
                        conn2.close()
                    except Exception:
                        pass
                    raise
            raise exc

    is_stream = hasattr(body, "read")
    can_retry = (not is_stream) and method.upper() in ("GET", "HEAD", "OPTIONS")
    try:
        pool, conn, resp = _try_once(proxy_url, can_retry)
        return pool, conn, resp, proxy_url
    except ConnectionRefusedError:
        if not proxy_url or not can_retry:
            raise
        pool, conn, resp = _try_once(None, can_retry)
        return pool, conn, resp, None


# ---------- URL, CSS, HTML, Redirect & Cookie Rewriting ----------

def rewrite_url(u, prefix, cur_base_prefix, primary_scheme, primary_netloc, cur_scheme, cur_netloc, proxy_external=True):
    """Rewrite a single URL found in HTML/CSS/Location headers into a Scheme A subpath URL."""
    if u is None:
        return u
    raw = str(u).strip()
    if not raw or raw.startswith("#"):
        return raw
    low = raw.lower()
    if low.startswith(("data:", "blob:", "javascript:", "mailto:", "tel:", "about:")):
        return raw
    if raw == prefix or raw.startswith(prefix + "/") or raw.startswith(prefix + "?") or raw.startswith(prefix + "#"):
        return raw
    if raw.startswith("//"):
        raw = f"{cur_scheme}:{raw}"
        low = raw.lower()

    if low.startswith(("http://", "https://", "ws://", "wss://")):
        pu = urlsplit(raw)
        if not pu.netloc:
            return raw
        qs = ("?" + pu.query) if pu.query else ""
        frag = ("#" + pu.fragment) if pu.fragment else ""
        path = pu.path or "/"
        p_key = _norm_host_key(primary_scheme, primary_netloc)
        u_key = _norm_host_key(pu.scheme, pu.netloc)
        if u_key == p_key:
            return f"{prefix}{path}{qs}{frag}"
        if proxy_external:
            mapped_scheme = "http" if pu.scheme.lower() in ("http", "ws") else "https"
            return f"{prefix}/_x/{mapped_scheme}/{pu.netloc}{path}{qs}{frag}"
        return raw

    if raw.startswith("/"):
        return f"{cur_base_prefix}{raw}"
    return raw


def rewrite_css(text, prefix, cur_base_prefix, primary_scheme, primary_netloc, cur_scheme, cur_netloc, proxy_external=True):
    """Rewrite url(...) and @import rules inside CSS text."""
    def _rw(u):
        return rewrite_url(
            u, prefix, cur_base_prefix, primary_scheme, primary_netloc, cur_scheme, cur_netloc, proxy_external
        )

    def _sub_url(m):
        if m.group(1) is not None:
            return f'url("{_rw(m.group(1))}")'
        if m.group(2) is not None:
            return f"url('{_rw(m.group(2))}')"
        return f"url({_rw(m.group(3))})"

    def _sub_imp(m):
        if m.group(2) is not None:
            return f'{m.group(1)}"{_rw(m.group(2))}"'
        return f"{m.group(1)}'{_rw(m.group(3))}'"

    out = _CSS_URL_RE.sub(_sub_url, text)
    out = _CSS_IMPORT_RE.sub(_sub_imp, out)
    return out


def _detect_html_charset(raw_bytes, content_type):
    if content_type:
        m = re.search(r"charset\s*=\s*[\"']?([a-zA-Z0-9._-]+)", content_type, re.IGNORECASE)
        if m:
            cs = m.group(1).strip().lower()
            return "gb18030" if cs in ("gb2312", "gbk") else cs
    head_bytes = raw_bytes[:8192]
    m = _CHARSET_META_RE.search(head_bytes)
    if m:
        cs = (m.group(1) or m.group(2)).decode("ascii", "ignore").strip().lower()
        if cs:
            return "gb18030" if cs in ("gb2312", "gbk") else cs
    return "utf-8"


def _escape_attr_val(val, quote):
    if quote == "'":
        return val.replace("'", "&#39;")
    return val.replace('"', "&quot;")


def _rewrite_srcset(val, rw_fn):
    # Split on commas that separate srcset candidates, avoiding data: URLs with commas.
    parts = []
    cur = []
    in_data = False
    for ch in val:
        if ch == "," and not in_data:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
        if not in_data and len(cur) >= 5 and "".join(cur).lstrip().lower().startswith("data:"):
            in_data = True
        elif in_data and ch.isspace():
            in_data = False
    if cur:
        parts.append("".join(cur))

    out = []
    for cand in parts:
        st = cand.strip()
        if not st:
            continue
        sp = st.split(None, 1)
        u_rw = rw_fn(sp[0])
        out.append(f"{u_rw} {sp[1]}" if len(sp) > 1 else u_rw)
    return ", ".join(out)


def _rewrite_open_tag(tag_str, rw_fn, rw_css_fn):
    m_name = _OPEN_TAG_NAME_RE.match(tag_str)
    if not m_name:
        return tag_str
    is_close, tag_name = bool(m_name.group(1)), m_name.group(2).lower()
    if is_close or tag_name.startswith("!"):
        return tag_str

    rest = tag_str[m_name.end():]
    self_close = False
    if rest.endswith("/>"):
        self_close = True
        attr_body = rest[:-2]
    elif rest.endswith(">"):
        attr_body = rest[:-1]
    else:
        return tag_str

    attrs = []
    pos = 0
    for am in _ATTR_RE.finditer(attr_body):
        if am.start() > pos and attr_body[pos:am.start()].strip():
            # Preserve unusual gap text as raw token if non-whitespace
            attrs.append(("__raw__", attr_body[pos:am.start()], ""))
        pos = am.end()
        k = am.group(1)
        if am.group(2) is not None:
            v, q = am.group(2), '"'
        elif am.group(3) is not None:
            v, q = am.group(3), "'"
        elif am.group(4) is not None:
            v, q = am.group(4), '"'
        else:
            v, q = None, ""
        attrs.append((k, v, q))

    attr_map = {k.lower(): (v or "") for k, v, _ in attrs if k != "__raw__" and v is not None}

    if tag_name == "meta":
        he = attr_map.get("http-equiv", "").strip().lower()
        nm = attr_map.get("name", "").strip().lower()
        if he in ("content-security-policy", "x-frame-options") or nm == "referrer":
            return ""

    rebuilt = [f"<{m_name.group(2)}"]
    for k, v, q in attrs:
        if k == "__raw__":
            rebuilt.append(" " + v.strip())
            continue
        kl = k.lower()
        if kl == "integrity":
            continue
        if v is None:
            rebuilt.append(f" {k}")
            continue
        new_v = v
        if tag_name == "meta":
            he = attr_map.get("http-equiv", "").strip().lower()
            if kl == "charset":
                new_v = "utf-8"
            elif kl == "content" and he == "content-type":
                new_v = re.sub(r"charset\s*=\s*[a-zA-Z0-9._-]+", "charset=utf-8", v, flags=re.IGNORECASE)
            elif kl == "content" and he == "refresh":
                mr = _META_REFRESH_RE.match(v)
                if mr:
                    new_v = f"{mr.group(1)}{mr.group(2)}{rw_fn(mr.group(3))}{mr.group(2)}{mr.group(4)}"
        else:
            if kl in _HTML_REWRITE_ATTRS:
                new_v = rw_fn(v)
            elif kl in ("srcset", "imagesrcset"):
                new_v = _rewrite_srcset(v, rw_fn)
            elif kl == "style":
                new_v = rw_css_fn(v)
            elif kl == "target" and v.strip().lower() in ("_top", "_parent"):
                new_v = "_self"

        rebuilt.append(f" {k}={q}{_escape_attr_val(new_v, q)}{q}")

    rebuilt.append(" />" if self_close else ">")
    return "".join(rebuilt)


PROXY_SHIM_JS = r"""(function(){
  if(window.__AB_P_INIT) return;
  window.__AB_P_INIT = 1;
  var C = window.__AB_P || {};
  var prefix = C.prefix || '';
  var curBase = C.curBase || prefix;
  var pScheme = C.pScheme || 'http';
  var pHost = (C.pHost || '').toLowerCase();
  var cScheme = C.cScheme || pScheme;
  var ext = !!C.ext;

  function normHostPort(scheme, host, port){
    var s = String(scheme || 'http').toLowerCase().replace(/:$/, '');
    if(s === 'ws') s = 'http';
    else if(s === 'wss') s = 'https';
    var h = String(host || '').toLowerCase();
    var p = String(port || '');
    if(!p && h.charAt(0) !== '['){
      var ci = h.lastIndexOf(':');
      if(ci > 0){ p = h.slice(ci + 1); h = h.slice(0, ci); }
    } else if(!p && h.charAt(0) === '['){
      var bi = h.indexOf(']:');
      if(bi > 0){ p = h.slice(bi + 2); h = h.slice(0, bi + 1); }
    }
    if((s === 'http' && p === '80') || (s === 'https' && p === '443')) p = '';
    return s + '://' + h + (p ? ':' + p : '');
  }

  function rw(u, isWs){
    if(u == null) return u;
    if(typeof URL !== 'undefined' && u instanceof URL) u = u.href;
    var s = String(u).trim();
    if(!s || s.charAt(0) === '#') return s;
    var low = s.toLowerCase();
    if(/^(data:|blob:|javascript:|mailto:|tel:|about:)/i.test(low)) return s;

    var out = s;
    if(prefix && (s === prefix || s.indexOf(prefix + '/') === 0 || s.indexOf(prefix + '?') === 0 || s.indexOf(prefix + '#') === 0)){
      out = s;
    } else {
      if(s.indexOf('//') === 0){
        s = cScheme + ':' + s;
        low = s.toLowerCase();
      }
      if(/^(https?|wss?):\/\//i.test(low)){
        try{
          var pu = new URL(s);
          var ms = pu.protocol.replace(/:$/, '').toLowerCase();
          if(ms === 'ws') ms = 'http';
          else if(ms === 'wss') ms = 'https';
          if(pu.host.toLowerCase() === location.host.toLowerCase() && (pu.pathname === prefix || pu.pathname.indexOf(prefix + '/') === 0)){
            out = pu.pathname + pu.search + pu.hash;
          } else if(normHostPort(ms, pu.hostname, pu.port) === normHostPort(pScheme, pHost, '') || pu.host.toLowerCase() === pHost){
            out = prefix + (pu.pathname || '/') + pu.search + pu.hash;
          } else if(pu.host.toLowerCase() === location.host.toLowerCase()){
            out = curBase + (pu.pathname || '/') + pu.search + pu.hash;
          } else if(ext){
            out = prefix + '/_x/' + ms + '/' + pu.host + (pu.pathname || '/') + pu.search + pu.hash;
          }
        }catch(e){}
      } else if(s.charAt(0) === '/'){
        out = curBase + s;
      }
    }

    if(isWs && out.charAt(0) === '/'){
      var wsProto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      return wsProto + '//' + location.host + out;
    }
    return out;
  }

  try{
    var origFetch = window.fetch;
    if(origFetch){
      window.fetch = function(input, init){
        try{
          if(typeof Request !== 'undefined' && input instanceof Request){
            var nu = rw(input.url);
            if(nu !== input.url){
              try{ input = new Request(nu, input); }
              catch(e2){ return origFetch.call(this, nu, init); }
            }
          } else if(typeof input === 'string' || (typeof URL !== 'undefined' && input instanceof URL)){
            input = rw(input);
          }
        }catch(e){}
        return origFetch.call(this, input, init);
      };
    }
  }catch(e){}

  try{
    var origXhrOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function(method, url){
      try{
        if(arguments.length >= 2 && url != null) arguments[1] = rw(url);
      }catch(e){}
      return origXhrOpen.apply(this, arguments);
    };
  }catch(e){}

  try{
    var OrigWS = window.WebSocket;
    if(OrigWS){
      window.WebSocket = class extends OrigWS {
        constructor(url, protocols){
          if(arguments.length > 1) super(rw(url, true), protocols);
          else super(rw(url, true));
        }
      };
    }
  }catch(e){}

  try{
    var OrigES = window.EventSource;
    if(OrigES){
      window.EventSource = class extends OrigES {
        constructor(url, opts){
          if(arguments.length > 1) super(rw(url), opts);
          else super(rw(url));
        }
      };
    }
  }catch(e){}

  try{
    if(navigator && navigator.sendBeacon){
      var origBeacon = navigator.sendBeacon.bind(navigator);
      navigator.sendBeacon = function(url, data){
        return origBeacon(rw(url), data);
      };
    }
  }catch(e){}

  try{
    if(navigator && navigator.serviceWorker){
      var swProto = Object.getPrototypeOf(navigator.serviceWorker) || navigator.serviceWorker;
      var swPrefix = prefix ? (prefix.charAt(0) === '/' ? prefix : '/' + prefix) : '';
      try{
        Object.defineProperty(navigator.serviceWorker, 'register', {
          configurable: true,
          value: function(){ return Promise.reject(new Error('ServiceWorker disabled inside AgentBridge proxy')); }
        });
      }catch(eReg){
        if(swProto && swProto.register){
          swProto.register = function(){ return Promise.reject(new Error('ServiceWorker disabled inside AgentBridge proxy')); };
        }
      }
      var origGetRegs = navigator.serviceWorker.getRegistrations && navigator.serviceWorker.getRegistrations.bind(navigator.serviceWorker);
      if(origGetRegs){
        var wrappedGetRegs = function(){
          return origGetRegs().then(function(regs){
            if(!swPrefix || !Array.isArray(regs)) return [];
            var scopedBase = location.origin + swPrefix + '/';
            return regs.filter(function(r){ return r && typeof r.scope === 'string' && r.scope.indexOf(scopedBase) === 0; });
          }).catch(function(){ return []; });
        };
        try{
          Object.defineProperty(navigator.serviceWorker, 'getRegistrations', {
            configurable: true,
            value: wrappedGetRegs
          });
        }catch(eRegs){
          if(swProto && swProto.getRegistrations){
            swProto.getRegistrations = wrappedGetRegs;
          }
        }
      }
    }
  }catch(e){}

  function notifyParent(){
    try{
      if(window.parent && window.parent !== window){
        window.parent.postMessage({
          type: 'ab_proxy_nav',
          title: document.title || '',
          href: location.href,
          path: location.pathname + location.search + location.hash
        }, '*');
      }
    }catch(e){}
  }

  try{
    var origPush = history.pushState;
    var origRep = history.replaceState;
    history.pushState = function(st, title, url){
      try{ if(arguments.length >= 3 && url != null && url !== '') arguments[2] = rw(url); }catch(e){}
      var r = origPush.apply(this, arguments);
      notifyParent();
      return r;
    };
    history.replaceState = function(st, title, url){
      try{ if(arguments.length >= 3 && url != null && url !== '') arguments[2] = rw(url); }catch(e){}
      var r = origRep.apply(this, arguments);
      notifyParent();
      return r;
    };
  }catch(e){}

  try{
    var origSetAttr = Element.prototype.setAttribute;
    var attrSet = {src:1, href:1, action:1, poster:1, formaction:1, 'data-src':1, 'data-href':1};
    Element.prototype.setAttribute = function(name, val){
      try{
        var nl = String(name || '').toLowerCase();
        if(attrSet[nl] && val != null) val = rw(val);
        else if(nl === 'target' && (String(val).toLowerCase() === '_top' || String(val).toLowerCase() === '_parent')) val = '_self';
      }catch(e){}
      return origSetAttr.call(this, name, val);
    };
  }catch(e){}

  function wrapProp(ctor, prop){
    try{
      var proto = ctor && ctor.prototype;
      if(!proto) return;
      var desc = Object.getOwnPropertyDescriptor(proto, prop);
      if(!desc || !desc.configurable || !desc.set || !desc.get) return;
      Object.defineProperty(proto, prop, {
        configurable: true,
        enumerable: desc.enumerable,
        get: function(){ return desc.get.call(this); },
        set: function(v){ return desc.set.call(this, rw(v)); }
      });
    }catch(e){}
  }
  wrapProp(window.HTMLScriptElement, 'src');
  wrapProp(window.HTMLLinkElement, 'href');
  wrapProp(window.HTMLImageElement, 'src');
  wrapProp(window.HTMLIFrameElement, 'src');
  wrapProp(window.HTMLAnchorElement, 'href');
  wrapProp(window.HTMLFormElement, 'action');
  wrapProp(window.HTMLMediaElement, 'src');
  wrapProp(window.HTMLSourceElement, 'src');

  try{
    var origOpen = window.open;
    if(origOpen){
      window.open = function(url, target, features){
        var nu = url ? rw(url) : url;
        var nt = (target === '_top' || target === '_parent') ? '_self' : target;
        return origOpen.call(this, nu, nt, features);
      };
    }
  }catch(e){}

  try{
    document.addEventListener('click', function(e){
      var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
      if(!a) return;
      var tgt = (a.getAttribute('target') || '').toLowerCase();
      if(tgt === '_top' || tgt === '_parent') a.setAttribute('target', '_self');
      var rawHref = a.getAttribute('href');
      if(rawHref){
        var nHref = rw(rawHref);
        if(nHref !== rawHref) a.setAttribute('href', nHref);
      }
    }, true);
  }catch(e){}

  try{
    window.addEventListener('message', function(e){
      if(e.source !== window.parent || !e.data || e.data.type !== 'ab_proxy_cmd') return;
      if(e.data.cmd === 'back') history.back();
      else if(e.data.cmd === 'forward') history.forward();
      else if(e.data.cmd === 'reload') location.reload();
    });
    window.addEventListener('load', notifyParent);
    window.addEventListener('popstate', notifyParent);
    window.addEventListener('hashchange', notifyParent);
    if(document.readyState !== 'loading') notifyParent();
    var titleEl = document.querySelector('title');
    if(titleEl && typeof MutationObserver !== 'undefined'){
      new MutationObserver(notifyParent).observe(titleEl, {childList:true, subtree:true, characterData:true});
    }
  }catch(e){}
})();"""


def _build_shim_tag(prefix, cur_base_prefix, primary_scheme, primary_netloc, cur_scheme, cur_netloc, proxy_external):
    cfg = {
        "prefix": prefix,
        "curBase": cur_base_prefix,
        "pScheme": primary_scheme,
        "pHost": primary_netloc.lower(),
        "cScheme": cur_scheme,
        "cHost": cur_netloc.lower(),
        "ext": bool(proxy_external),
    }
    cfg_json = json.dumps(cfg, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return f'<script data-ab-proxy="1">window.__AB_P={cfg_json};{PROXY_SHIM_JS}</script>'


def rewrite_html(raw_bytes, content_type, prefix, cur_base_prefix, primary_scheme, primary_netloc, cur_scheme, cur_netloc, proxy_external=True):
    """Rewrite HTML URLs, inline styles, CSP/XFO metas, and inject the JS runtime shim."""
    charset = _detect_html_charset(raw_bytes, content_type)
    try:
        text = raw_bytes.decode(charset, errors="replace")
    except LookupError:
        text = raw_bytes.decode("utf-8", errors="replace")

    def _rw(u):
        return rewrite_url(
            u, prefix, cur_base_prefix, primary_scheme, primary_netloc, cur_scheme, cur_netloc, proxy_external
        )

    def _rw_css(c):
        return rewrite_css(
            c, prefix, cur_base_prefix, primary_scheme, primary_netloc, cur_scheme, cur_netloc, proxy_external
        )

    def _sub_tok(m):
        tok = m.group(0)
        if tok.startswith("<!--"):
            return tok
        low = tok.lower()
        if low.startswith("<script"):
            gt = tok.find(">")
            # Find closing > of opening <script ...> respecting quotes
            i, q = 7, None
            while i < len(tok):
                ch = tok[i]
                if q:
                    if ch == q:
                        q = None
                else:
                    if ch in ('"', "'"):
                        q = ch
                    elif ch == ">":
                        gt = i
                        break
                i += 1
            if gt == -1:
                return tok
            return _rewrite_open_tag(tok[: gt + 1], _rw, _rw_css) + tok[gt + 1 :]
        if low.startswith("<style"):
            i, q, gt = 6, None, -1
            while i < len(tok):
                ch = tok[i]
                if q:
                    if ch == q:
                        q = None
                else:
                    if ch in ('"', "'"):
                        q = ch
                    elif ch == ">":
                        gt = i
                        break
                i += 1
            if gt == -1:
                return tok
            end_idx = low.rfind("</style")
            if end_idx > gt:
                open_part = _rewrite_open_tag(tok[: gt + 1], _rw, _rw_css)
                body_part = _rw_css(tok[gt + 1 : end_idx])
                return open_part + body_part + tok[end_idx:]
            return tok
        return _rewrite_open_tag(tok, _rw, _rw_css)

    rewritten = _HTML_TOKEN_RE.sub(_sub_tok, text)
    shim = _build_shim_tag(
        prefix, cur_base_prefix, primary_scheme, primary_netloc, cur_scheme, cur_netloc, proxy_external
    )

    if _HEAD_INSERT_RE.search(rewritten):
        rewritten = _HEAD_INSERT_RE.sub(lambda m: m.group(1) + shim, rewritten, count=1)
    elif _HTML_INSERT_RE.search(rewritten):
        rewritten = _HTML_INSERT_RE.sub(lambda m: m.group(1) + shim, rewritten, count=1)
    elif _DOCTYPE_INSERT_RE.search(rewritten):
        rewritten = _DOCTYPE_INSERT_RE.sub(lambda m: m.group(1) + shim, rewritten, count=1)
    else:
        rewritten = shim + rewritten

    is_xhtml = "xhtml" in (content_type or "").lower()
    out_ct = "application/xhtml+xml; charset=utf-8" if is_xhtml else "text/html; charset=utf-8"
    return rewritten.encode("utf-8"), out_ct


def rewrite_set_cookie(cookie_val, prefix):
    """Rewrite Set-Cookie Domain/Path/Secure/SameSite for HTTP subpath mounting."""
    parts = [p.strip() for p in str(cookie_val or "").split(";")]
    if not parts:
        return cookie_val
    kv = parts[0]
    out_attrs = []
    has_path = False
    clean_prefix = prefix.rstrip("/")
    for attr in parts[1:]:
        if not attr:
            continue
        low = attr.lower()
        if low.startswith("domain="):
            continue
        if low == "secure":
            continue
        if low.startswith("samesite="):
            sv = attr.split("=", 1)[1].strip().lower()
            out_attrs.append("SameSite=Lax" if sv == "none" else attr)
            continue
        if low.startswith("path="):
            has_path = True
            pv = attr.split("=", 1)[1].strip() or "/"
            if not pv.startswith("/"):
                pv = "/" + pv
            if pv == clean_prefix or pv.startswith(clean_prefix + "/"):
                out_attrs.append(f"Path={pv}")
            else:
                out_attrs.append(f"Path={clean_prefix}{pv}")
            continue
        out_attrs.append(attr)
    if not has_path:
        out_attrs.append(f"Path={clean_prefix}/")
    return "; ".join([kv] + out_attrs)


def _decode_body(raw_bytes, content_encoding):
    enc = (content_encoding or "").lower()
    if "gzip" in enc and raw_bytes:
        try:
            return gzip.decompress(raw_bytes)
        except Exception:
            return raw_bytes
    if "deflate" in enc and raw_bytes:
        try:
            return zlib.decompress(raw_bytes)
        except Exception:
            try:
                return zlib.decompress(raw_bytes, -zlib.MAX_WBITS)
            except Exception:
                return raw_bytes
    return raw_bytes


# ---------- Connectivity Probe ----------

def _origin_base(raw_url):
    try:
        u = urlsplit(str(raw_url or "").strip())
        if not u.scheme or not u.netloc:
            return ""
        host = (u.hostname or "").lower()
        port = u.port or (443 if u.scheme.lower() == "https" else 80)
        h_disp = f"[{host}]" if ":" in host else host
        is_default = (u.scheme.lower() == "https" and port == 443) or (u.scheme.lower() == "http" and port == 80)
        return f"{u.scheme.lower()}://{h_disp}" + ("" if is_default else f":{port}")
    except Exception:
        return ""


def _origin_matches_csp_source(embed_origin, token, target_origin=""):
    """Check whether embed_origin is permitted by a single CSP frame-ancestors source token."""
    tok = str(token or "").strip().lower()
    if not tok or tok == "'none'":
        return False
    if tok == "*":
        return True
    e_norm = _origin_base(embed_origin)
    t_norm = _origin_base(target_origin)
    if tok == "'self'":
        return bool(e_norm and t_norm and e_norm == t_norm)
    if tok.endswith(":") and "://" not in tok:
        return bool(embed_origin and urlsplit(embed_origin).scheme.lower() == tok[:-1])
    if not embed_origin:
        return False
    try:
        eu = urlsplit(embed_origin)
    except Exception:
        return False
    e_scheme = (eu.scheme or "").lower()
    e_host = (eu.hostname or "").lower()
    e_port = eu.port or (443 if e_scheme == "https" else 80 if e_scheme == "http" else None)

    pat = tok
    if "://" in pat:
        p_scheme, rest = pat.split("://", 1)
        if p_scheme != e_scheme:
            return False
    else:
        rest = pat
    rest = rest.split("/", 1)[0]
    p_port = None
    if rest.startswith("["):
        end_b = rest.find("]")
        if end_b == -1:
            return False
        p_host = rest[1:end_b]
        after = rest[end_b + 1 :]
        if after.startswith(":"):
            p_port = after[1:]
    else:
        if ":" in rest:
            p_host, p_port = rest.rsplit(":", 1)
        else:
            p_host = rest

    if p_host.startswith("*."):
        suffix = p_host[1:]
        if not (e_host.endswith(suffix) and len(e_host) > len(suffix)):
            return False
    elif p_host != "*" and p_host != e_host:
        return False

    if p_port is None:
        return True
    if p_port == "*":
        return True
    try:
        return e_port == int(p_port)
    except ValueError:
        return False


def _detect_frame_block(xfo, csp, embed_origin="", target_origin=""):
    """Detect whether X-Frame-Options or CSP frame-ancestors blocks embedding from embed_origin.

    Per W3C CSP Level 2/3, when CSP ``frame-ancestors`` is present it supersedes ``X-Frame-Options``.
    """
    csp_raw = str(csp or "")
    m = re.search(r"(?:^|;)\s*frame-ancestors\s+([^;]+)", csp_raw, re.I)
    if m:
        val = m.group(1).strip()
        tokens = [t.strip() for t in val.split() if t.strip()]
        if any(_origin_matches_csp_source(embed_origin, tok, target_origin) for tok in tokens):
            return False, ""
        return True, f"CSP frame-ancestors {val[:60]}"

    xfo_raw = str(xfo or "").strip()
    xfo_low = xfo_raw.lower()
    if "deny" in xfo_low:
        return True, f"X-Frame-Options: {xfo_raw}"
    if "sameorigin" in xfo_low:
        e_norm = _origin_base(embed_origin)
        t_norm = _origin_base(target_origin)
        if e_norm and t_norm and e_norm == t_norm:
            return False, ""
        return True, f"X-Frame-Options: {xfo_raw}"
    return False, ""


def _http_probe_once(start_url, use_system_proxy=True, insecure_tls=True, timeout=10):
    """Execute HTTP GET (following up to 4 redirects) and return raw probe metrics & headers."""
    cur_url = start_url
    via_proxy = None
    last_status = 0
    raw_head = b""
    ct = ""
    ce = ""
    xfo = ""
    csp = ""
    for _ in range(4):
        u = urlsplit(cur_url)
        scheme = (u.scheme or "http").lower()
        netloc = u.netloc
        path_qs = (u.path or "/") + ("?" + u.query if u.query else "")
        px = resolve_proxy_for_url(cur_url, use_system_proxy=use_system_proxy)
        hdrs = {
            "Host": netloc,
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AgentBridge/3.4",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
        }
        pool, conn, resp, eff_px = _upstream_open(
            scheme, netloc, path_qs, "GET", hdrs, None, px, insecure_tls, timeout
        )
        via_proxy = eff_px
        reusable = False
        try:
            last_status = int(resp.status)
            ct = resp.getheader("Content-Type") or ""
            ce = resp.getheader("Content-Encoding") or ""
            xfo = resp.getheader("X-Frame-Options") or ""
            csp = resp.getheader("Content-Security-Policy") or ""
            loc = resp.getheader("Location")
            chunks = []
            total = 0
            while total < 65536:
                c = resp.read1(16384)
                if not c:
                    reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
                    break
                chunks.append(c)
                total += len(c)
            raw_head = b"".join(chunks)
        finally:
            _finish_pool_conn(pool, conn, resp, reusable)
        if last_status in (301, 302, 303, 307, 308) and loc:
            cur_url = urljoin(cur_url, loc)
            continue
        break
    return {
        "finalUrl": cur_url,
        "status": last_status,
        "viaProxy": via_proxy,
        "rawHead": raw_head,
        "ct": ct,
        "ce": ce,
        "xfo": xfo,
        "csp": csp,
    }


def _is_local_host_ip(host_str):
    """Return True if ``host_str`` is an IP assigned to this host (or loopback)."""
    raw = str(host_str or "").strip().strip("[]")
    if not raw:
        return False
    if _is_loopback_host(raw):
        return True
    try:
        fam = socket.AF_INET6 if ":" in raw else socket.AF_INET
        with socket.socket(fam, socket.SOCK_DGRAM) as s:
            s.connect((raw, 9))
            local_ip = str(s.getsockname()[0] or "").split("%", 1)[0]
            return local_ip.lower() == raw.lower()
    except Exception:
        return False


def _port_matches_spec(port, port_specs):
    if not port_specs:
        return True
    p = int(port)
    for spec in port_specs:
        s = str(spec or "").strip()
        if not s or s in ("*", "Any", "RPC", "RPC-EPMap"):
            continue
        if "-" in s:
            a, _, b = s.partition("-")
            try:
                if int(a) <= p <= int(b):
                    return True
            except Exception:
                pass
        else:
            try:
                if int(s) == p:
                    return True
            except Exception:
                pass
    return False


def _diagnose_local_direct_port_windows(port, target_host=""):
    """Read-only Windows check for loopback-only binding or Inbound Firewall Block rules (~120ms)."""
    if os.name != "nt":
        return {"ok": True}
    try:
        import ctypes
        import ctypes.wintypes as wt
        import winreg

        port_int = int(port)
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            text=True, errors="replace", timeout=3.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        listeners = []
        suffix = f":{port_int}"
        for ln in out.splitlines():
            parts = ln.split()
            if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
                laddr = parts[1]
                if laddr.endswith(suffix):
                    ip_part = laddr[:-len(suffix)].strip("[]")
                    try:
                        pid = int(parts[4])
                    except Exception:
                        pid = 0
                    listeners.append((ip_part, pid))

        if not listeners:
            return {"ok": True}

        target_norm = str(target_host or "").strip("[]").lower()
        non_loop = [
            (ip, pid) for ip, pid in listeners
            if ip in ("0.0.0.0", "::", "*") or not _is_loopback_host(ip) or (target_norm and ip.lower() == target_norm)
        ]
        if not non_loop and target_norm and not _is_loopback_host(target_norm):
            return {
                "ok": False,
                "reason": "loopback_only",
                "detail": f"目标仅监听本机回环，局域网 / Tailscale 其他设备无法直连端口 {port_int}",
            }

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        pid_to_exe = {}
        for _, pid in (non_loop or listeners):
            if pid <= 0 or pid in pid_to_exe:
                continue
            exe = ""
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if h:
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    sz = wt.DWORD(1024)
                    if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                        exe = os.path.normpath(buf.value)
                finally:
                    k32.CloseHandle(h)
            pid_to_exe[pid] = exe

        exe_map = {os.path.normcase(e): e for e in pid_to_exe.values() if e}
        if not exe_map:
            return {"ok": True}

        reg_path = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules"
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_path)
        try:
            idx = 0
            while True:
                try:
                    _, val, _ = winreg.EnumValue(key, idx)
                    idx += 1
                except OSError:
                    break
                if "Action=Block" not in val or "Dir=In" not in val or "Active=TRUE" not in val:
                    continue
                fields = str(val).split("|")
                app_raw = ""
                proto_val = ""
                profiles = []
                lports = []
                for fld in fields:
                    if fld.startswith("App="):
                        app_raw = fld[4:]
                    elif fld.startswith("Protocol="):
                        proto_val = fld[9:]
                    elif fld.startswith("Profile="):
                        profiles.append(fld[8:].strip().lower())
                    elif fld.startswith("LPort="):
                        lports.append(fld[6:].strip())
                if proto_val and proto_val not in ("6", "256"):
                    continue
                if profiles and not any(pr in profiles for pr in ("private", "public")):
                    continue
                if not _port_matches_spec(port_int, lports):
                    continue
                app_norm = os.path.normcase(os.path.normpath(os.path.expandvars(app_raw))) if app_raw else ""
                if app_norm and app_norm in exe_map:
                    real_exe = exe_map[app_norm]
                    fix_cmd = (
                        'Get-NetFirewallRule -Direction Inbound -Action Block | '
                        f'Where-Object {{ ($_ | Get-NetFirewallApplicationFilter).Program -ieq "{real_exe}" }} | '
                        'Set-NetFirewallRule -Action Allow'
                    )
                    return {
                        "ok": False,
                        "reason": "firewall_blocked",
                        "exe": real_exe,
                        "detail": f"Windows 防火墙阻止了 {os.path.basename(real_exe)} 的入站连接，其他设备无法直连端口 {port_int}",
                        "fixCmd": fix_cmd,
                    }
        finally:
            winreg.CloseKey(key)
        return {"ok": True}
    except Exception:
        return {"ok": True}


def probe_mount_url(raw_url, use_system_proxy=True, insecure_tls=True, timeout=10, direct_url="", embed_origin=""):
    """Test reachability, direct-connect viability, and iframe embed policy of a target URL."""
    t0 = time.monotonic()
    try:
        cur_url = normalize_mount_url(raw_url)
    except Exception as e:
        return {
            "ok": False, "reachable": False, "status": 0, "ms": 0, "title": "",
            "viaProxy": "", "finalUrl": "", "error": str(e),
            "frameBlocked": False, "frameBlockReason": "", "isLoopback": False,
            "directReachable": False, "directError": "",
            "firewallBlocked": False, "firewallExe": "", "firewallFixCmd": "",
            "recommendedMode": "direct", "recommendReason": "",
        }

    try:
        res = _http_probe_once(cur_url, use_system_proxy=use_system_proxy, insecure_tls=insecure_tls, timeout=timeout)
        final_url = res["finalUrl"]
        last_status = res["status"]
        via_proxy = res["viaProxy"]
        raw_head = res["rawHead"]
        ct = res["ct"]
        ce = res["ce"]
        xfo = res["xfo"]
        csp = res["csp"]

        title = ""
        if "html" in ct.lower() or not ct:
            dec = _decode_body(raw_head, ce)
            cs = _detect_html_charset(dec, ct)
            try:
                txt = dec.decode(cs, errors="replace")
            except LookupError:
                txt = dec.decode("utf-8", errors="replace")
            mt = _TITLE_RE.search(txt)
            if mt:
                title = re.sub(r"\s+", " ", mt.group(1)).strip()[:120]

        cu = urlsplit(cur_url)
        ch = (cu.hostname or "").strip("[]")
        cp = cu.port or (443 if (cu.scheme or "").lower() == "https" else 80)
        is_loopback = _is_loopback_host(ch)
        direct_reachable = True
        direct_error = ""
        firewall_blocked = False
        firewall_exe = ""
        firewall_fix_cmd = ""
        eff_xfo = xfo
        eff_csp = csp
        policy_url = final_url
        diag_host = "" if is_loopback else ch
        diag_port = cp

        if direct_url:
            try:
                norm_direct = normalize_mount_url(direct_url)
            except Exception:
                norm_direct = ""
            if norm_direct and norm_direct != cur_url:
                du = urlsplit(norm_direct)
                dh = (du.hostname or "").strip("[]")
                dp = du.port or (443 if (du.scheme or "").lower() == "https" else 80)
                diag_host, diag_port = dh, dp
                if dh and not _is_loopback_host(dh):
                    tcp_ok = False
                    try:
                        with socket.create_connection((dh, int(dp)), timeout=1.5):
                            tcp_ok = True
                    except Exception:
                        tcp_ok = False
                    if not tcp_ok:
                        direct_reachable = False
                        direct_error = (
                            "目标仅监听本机回环 (127.0.0.1)，无法从当前地址直连"
                            if is_loopback else f"直连地址不可达 ({dh}:{dp})"
                        )
                    else:
                        try:
                            dres = _http_probe_once(
                                norm_direct,
                                use_system_proxy=False,
                                insecure_tls=insecure_tls,
                                timeout=min(timeout, 5),
                            )
                            if dres["status"] == 403 and last_status < 400:
                                direct_reachable = False
                                direct_error = "目标服务拒绝当前直连主机头 (HTTP 403)"
                            else:
                                eff_xfo = dres["xfo"]
                                eff_csp = dres["csp"]
                                policy_url = dres["finalUrl"]
                        except Exception as de:
                            direct_reachable = False
                            direct_error = f"直连探测失败: {_format_upstream_err((du.scheme or 'http').lower(), de)}"

        if direct_reachable and diag_host and not _is_loopback_host(diag_host) and (is_loopback or _is_local_host_ip(diag_host)):
            diag = _diagnose_local_direct_port_windows(int(diag_port), diag_host)
            if not diag.get("ok"):
                direct_reachable = False
                direct_error = diag.get("detail") or "目标端口当前无法被远端直连"
                firewall_blocked = (diag.get("reason") == "firewall_blocked")
                firewall_exe = diag.get("exe", "")
                firewall_fix_cmd = diag.get("fixCmd", "")

        target_origin = _origin_base(policy_url)
        frame_blocked, frame_reason = _detect_frame_block(
            eff_xfo, eff_csp, embed_origin=embed_origin, target_origin=target_origin
        )
        rec_mode = "proxy" if (frame_blocked or not direct_reachable) else "direct"
        if frame_blocked:
            rec_reason = f"目标设置了防嵌套头 ({frame_reason})，建议使用兼容反代"
        elif not direct_reachable:
            rec_reason = direct_error
        else:
            rec_reason = ""
        ms = max(1, int((time.monotonic() - t0) * 1000))
        return {
            "ok": True,
            "reachable": True,
            "status": last_status,
            "ms": ms,
            "title": title,
            "viaProxy": via_proxy or "direct",
            "finalUrl": final_url,
            "error": "",
            "frameBlocked": frame_blocked,
            "frameBlockReason": frame_reason,
            "isLoopback": is_loopback,
            "directReachable": direct_reachable,
            "directError": direct_error,
            "firewallBlocked": firewall_blocked,
            "firewallExe": firewall_exe,
            "firewallFixCmd": firewall_fix_cmd,
            "recommendedMode": rec_mode,
            "recommendReason": rec_reason,
        }
    except Exception as e:
        ms = max(1, int((time.monotonic() - t0) * 1000))
        err_scheme = (urlsplit(cur_url).scheme or "http").lower()
        return {
            "ok": True,
            "reachable": False,
            "status": 0,
            "ms": ms,
            "title": "",
            "viaProxy": "direct",
            "finalUrl": cur_url,
            "error": _format_upstream_err(err_scheme, e),
            "frameBlocked": False,
            "frameBlockReason": "",
            "isLoopback": _is_loopback_host(urlsplit(cur_url).hostname or ""),
            "directReachable": False,
            "directError": "",
            "firewallBlocked": False,
            "firewallExe": "",
            "firewallFixCmd": "",
            "recommendedMode": "direct",
            "recommendReason": "",
        }


_STREAM_BODY_THRESHOLD = 1024 * 1024


class _LimitedBodyReader:
    """Bounded streaming reader for forwarding large HTTP bodies without RAM buffering."""

    def __init__(self, rfile, total_len):
        self._rfile = rfile
        self._rem = max(0, int(total_len))

    def read(self, size=65536):
        if self._rem <= 0:
            return b""
        n = min(self._rem, 65536) if (size is None or size < 0) else min(self._rem, int(size))
        if n <= 0:
            return b""
        chunk = self._rfile.read(n)
        if not chunk:
            self._rem = 0
            return b""
        self._rem -= len(chunk)
        return chunk


def _prepare_client_request_body(handler):
    """Return (body_or_reader, content_length, is_stream)."""
    te = (handler.headers.get("Transfer-Encoding") or "").lower()
    if "chunked" in te:
        data = _read_client_request_body(handler)
        return data, (len(data) if data is not None else None), False
    cl_raw = handler.headers.get("Content-Length")
    if not cl_raw:
        return None, None, False
    cl = int(cl_raw)
    if cl <= 0:
        return b"", 0, False
    if cl <= _STREAM_BODY_THRESHOLD:
        data = handler.rfile.read(cl)
        return data, len(data), False
    return _LimitedBodyReader(handler.rfile, cl), cl, True


# ---------- HTTP & WebSocket Proxy Execution ----------

def _read_client_request_body(handler):
    te = (handler.headers.get("Transfer-Encoding") or "").lower()
    if "chunked" in te:
        out = bytearray()
        while True:
            line = handler.rfile.readline(65536)
            if not line:
                break
            sz_hex = line.split(b";", 1)[0].strip()
            if not sz_hex:
                continue
            sz = int(sz_hex, 16)
            if sz == 0:
                while True:
                    tl = handler.rfile.readline(65536)
                    if not tl or tl in (b"\r\n", b"\n"):
                        break
                break
            if len(out) + sz > _MAX_REQ_BODY_BYTES:
                raise ValueError("请求体过大")
            out.extend(handler.rfile.read(sz))
            handler.rfile.read(2)  # trailing CRLF
        return bytes(out)

    cl_raw = handler.headers.get("Content-Length")
    if not cl_raw:
        return None
    cl = int(cl_raw)
    if cl <= 0:
        return b""
    if cl > _MAX_REQ_BODY_BYTES:
        raise ValueError("请求体超过 64 MB 上限")
    return handler.rfile.read(cl)


def _rewrite_referer_header(ref_val, prefix, cur_base_prefix, cur_scheme, cur_netloc):
    if not ref_val:
        return None
    ru = urlsplit(ref_val)
    rpath = ru.path or "/"
    sub_prefix = cur_base_prefix.rstrip("/")
    main_prefix = prefix.rstrip("/")
    target_path = None
    if sub_prefix and (rpath == sub_prefix or rpath.startswith(sub_prefix + "/")):
        target_path = rpath[len(sub_prefix):] or "/"
    elif main_prefix and (rpath == main_prefix or rpath.startswith(main_prefix + "/")):
        rest = rpath[len(main_prefix):] or "/"
        if not rest.startswith("/_x/"):
            target_path = rest
    if target_path is None:
        return None
    out = f"{cur_scheme}://{cur_netloc}{target_path}"
    if ru.query:
        out += "?" + ru.query
    return out


def _build_upstream_req_headers(handler, cur_scheme, cur_netloc, prefix, cur_base_prefix, for_ws=False):
    hdrs = {}
    for k, v in handler.headers.items():
        kl = k.lower()
        if for_ws:
            if kl in ("host", "origin", "referer", "x-ab-proxy-prefix", "proxy-connection", "keep-alive", "accept-encoding"):
                continue
        else:
            if kl in _HOP_BY_HOP or kl in ("host", "origin", "referer", "x-ab-proxy-prefix", "content-length", "accept-encoding"):
                continue
        hdrs[k] = v

    hdrs["Host"] = cur_netloc
    if "Origin" in handler.headers or any(k.lower() == "origin" for k in handler.headers.keys()):
        hdrs["Origin"] = f"{cur_scheme}://{cur_netloc}"
    ref = _rewrite_referer_header(handler.headers.get("Referer"), prefix, cur_base_prefix, cur_scheme, cur_netloc)
    if ref:
        hdrs["Referer"] = ref
    if not for_ws:
        client_ae = (handler.headers.get("Accept-Encoding") or "").lower()
        encs = []
        if "gzip" in client_ae:
            encs.append("gzip")
        if "deflate" in client_ae:
            encs.append("deflate")
        hdrs["Accept-Encoding"] = ", ".join(encs) if encs else "identity"
    return hdrs


def _send_json_err(handler, status, msg):
    try:
        st_int = int(status)
    except Exception:
        st_int = 500
    if st_int >= 500:
        msg_str = str(msg or "")
        diag_log(
            "WARN", "proxy", "proxy.upstream_error",
            status=st_int,
            path=str(getattr(handler, "path", "") or "")[:160],
            err=msg_str[:300],
            dedupe_key=f"proxy5xx:{msg_str[:80]}",
            cooldown_s=30.0,
        )
    body = json.dumps({"ok": False, "error": msg}, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _send_redirect(handler, location):
    handler.send_response(302)
    handler.send_header("Location", location)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def _pump_bidirectional(sock_a, sock_b):
    """Relay raw TCP/TLS bytes between two sockets until either closes."""
    done = threading.Event()

    def _pipe(src, dst):
        try:
            while not done.is_set():
                data = src.recv(32768)
                if not data:
                    break
                dst.sendall(data)
        except Exception:
            pass
        finally:
            done.set()
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass

    t1 = threading.Thread(target=_pipe, args=(sock_a, sock_b), daemon=True)
    t2 = threading.Thread(target=_pipe, args=(sock_b, sock_a), daemon=True)
    t1.start()
    t2.start()
    done.wait()
    t1.join(timeout=1.5)
    t2.join(timeout=1.5)
    for s in (sock_a, sock_b):
        try:
            s.close()
        except Exception:
            pass


def _read_raw_http_response_head(sock):
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise EOFError("上游 WebSocket 握手意外关闭")
        buf.extend(chunk)
        if len(buf) > 65536:
            raise OSError("上游 WebSocket 响应头过长")
    head_bytes, rest = bytes(buf).split(b"\r\n\r\n", 1)
    head_str = head_bytes.decode("latin-1", "replace")
    lines = head_str.split("\r\n")
    status_line = lines[0] if lines else "HTTP/1.1 502 Bad Gateway"
    parts = status_line.split(None, 2)
    status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 502
    headers = []
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            headers.append((k.strip(), v.strip()))
    return status, status_line, headers, rest


def _handle_websocket_proxy(handler, mount, cur_scheme, cur_netloc, path_qs, prefix, cur_base_prefix):
    target_url = f"{cur_scheme}://{cur_netloc}{path_qs}"
    px = resolve_proxy_for_url(target_url, use_system_proxy=mount.get("useSystemProxy", True))
    u = urlsplit(target_url)
    host = (u.hostname or "").strip("[]")
    port = u.port or (443 if cur_scheme == "https" else 80)

    try:
        up_sock = _open_upstream_socket(
            cur_scheme,
            host,
            port,
            proxy_url=px,
            insecure_tls=mount.get("insecureTls", True),
            timeout=15,
        )
    except Exception as e:
        _send_json_err(handler, 502, f"WebSocket 上游连接失败: {e}")
        return

    try:
        req_hdrs = _build_upstream_req_headers(handler, cur_scheme, cur_netloc, prefix, cur_base_prefix, for_ws=True)
        lines = [f"GET {path_qs} HTTP/1.1"]
        for k, v in req_hdrs.items():
            lines.append(f"{k}: {v}")
        lines.append("")
        lines.append("")
        up_sock.sendall("\r\n".join(lines).encode("latin-1"))

        status, status_line, resp_hdrs, extra = _read_raw_http_response_head(up_sock)
        out_lines = [status_line]
        for k, v in resp_hdrs:
            kl = k.lower()
            if kl == "set-cookie":
                out_lines.append(f"Set-Cookie: {rewrite_set_cookie(v, prefix)}")
            elif kl in ("x-frame-options", "content-security-policy", "strict-transport-security"):
                continue
            else:
                out_lines.append(f"{k}: {v}")
        out_lines.append("")
        out_lines.append("")
        handler.connection.sendall("\r\n".join(out_lines).encode("latin-1"))
        if extra:
            handler.connection.sendall(extra)

        # Drain any already-buffered bytes from handler.rfile before raw socket pumping.
        try:
            if hasattr(handler.rfile, "peek") and handler.rfile.peek(1):
                pre = handler.rfile.read1(65536)
                if pre:
                    up_sock.sendall(pre)
        except Exception:
            pass

        if status == 101:
            up_sock.settimeout(None)
            handler.connection.settimeout(None)
            handler.close_connection = True
            _pump_bidirectional(handler.connection, up_sock)
        else:
            up_sock.close()
            handler.close_connection = True
    except Exception:
        try:
            up_sock.close()
        except Exception:
            pass
        handler.close_connection = True


def _write_chunked_body(handler, resp):
    while True:
        chunk = resp.read1(65536)
        if not chunk:
            break
        handler.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
        handler.wfile.flush()
    handler.wfile.write(b"0\r\n\r\n")
    handler.wfile.flush()


def _stream_sse_body(handler, resp, conn=None):
    sock = getattr(conn, "sock", None) if conn is not None else None
    if sock is not None:
        try:
            sock.settimeout(90.0)
        except OSError:
            pass
    try:
        while True:
            chunk = resp.read1(65536)
            if not chunk:
                break
            handler.wfile.write(chunk)
            handler.wfile.flush()
    except (TimeoutError, OSError):
        pass


def _handle_local_http_proxy(handler, method, mount, cur_scheme, cur_netloc, path_qs, prefix, cur_base_prefix):
    _set_tcp_nodelay(getattr(handler, "connection", None))
    primary_scheme, primary_netloc, _ = split_mount_url(mount["url"])
    proxy_external = bool(mount.get("proxyExternal", True))
    insecure_tls = bool(mount.get("insecureTls", True))
    use_sys_proxy = bool(mount.get("useSystemProxy", True))

    try:
        req_body, req_len, is_stream = _prepare_client_request_body(handler)
    except Exception as e:
        _send_json_err(handler, 413, str(e))
        return

    req_hdrs = _build_upstream_req_headers(handler, cur_scheme, cur_netloc, prefix, cur_base_prefix, for_ws=False)
    if req_len is not None:
        req_hdrs["Content-Length"] = str(req_len)

    target_url = f"{cur_scheme}://{cur_netloc}{path_qs}"
    px = resolve_proxy_for_url(target_url, use_system_proxy=use_sys_proxy)
    timeout = 60 if method in ("POST", "PUT", "PATCH", "DELETE") else 30
    if is_stream:
        timeout = max(timeout, 120)

    try:
        pool, conn, resp, _ = _upstream_open(
            cur_scheme, cur_netloc, path_qs, method, req_hdrs, req_body, px, insecure_tls, timeout
        )
    except Exception as e:
        if is_stream:
            handler.close_connection = True
        _send_json_err(handler, 502, f"目标网页转发失败 ({cur_scheme}://{cur_netloc}): {_format_upstream_err(cur_scheme, e)}")
        return

    reusable = False
    try:
        status = int(resp.status)
        ct = resp.getheader("Content-Type") or ""
        ct_low = ct.lower()
        ce = resp.getheader("Content-Encoding") or ""
        cl_hdr = resp.getheader("Content-Length")
        cl_val = int(cl_hdr) if (cl_hdr and cl_hdr.isdigit()) else None

        is_html = ("text/html" in ct_low) or ("application/xhtml+xml" in ct_low)
        is_css = "text/css" in ct_low
        can_buffer_rewrite = (
            method != "HEAD"
            and status not in (204, 304)
            and not (100 <= status < 200)
            and (is_html or is_css)
            and (cl_val is None or cl_val <= _MAX_REWRITE_BYTES)
        )

        # Collect rewritten response headers
        out_headers = []
        for k, v in resp.getheaders():
            kl = k.lower()
            if kl in _STRIP_RESP_HEADERS:
                continue
            if kl == "location":
                abs_loc = urljoin(target_url, v)
                rw_loc = rewrite_url(
                    abs_loc, prefix, cur_base_prefix, primary_scheme, primary_netloc,
                    cur_scheme, cur_netloc, proxy_external,
                )
                out_headers.append(("Location", rw_loc))
            elif kl == "set-cookie":
                out_headers.append(("Set-Cookie", rewrite_set_cookie(v, prefix)))
            else:
                out_headers.append((k, v))

        if can_buffer_rewrite:
            buf = bytearray()
            exceeded = False
            while True:
                c = resp.read1(65536)
                if not c:
                    reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
                    break
                buf.extend(c)
                if len(buf) > _MAX_REWRITE_BYTES:
                    exceeded = True
                    break

            if not exceeded:
                dec = _decode_body(bytes(buf), ce)
                if is_html:
                    new_body, new_ct = rewrite_html(
                        dec, ct, prefix, cur_base_prefix, primary_scheme, primary_netloc,
                        cur_scheme, cur_netloc, proxy_external,
                    )
                else:
                    cs = _detect_html_charset(dec, ct)
                    try:
                        css_txt = dec.decode(cs, errors="replace")
                    except LookupError:
                        css_txt = dec.decode("utf-8", errors="replace")
                    new_body = rewrite_css(
                        css_txt, prefix, cur_base_prefix, primary_scheme, primary_netloc,
                        cur_scheme, cur_netloc, proxy_external,
                    ).encode("utf-8")
                    new_ct = "text/css; charset=utf-8"

                use_gz = len(new_body) > 600 and "gzip" in (handler.headers.get("Accept-Encoding") or "")
                if use_gz:
                    new_body = gzip.compress(new_body, 5)

                handler.send_response(status)
                has_ct = False
                for k, v in out_headers:
                    if k.lower() == "content-type":
                        handler.send_header("Content-Type", new_ct)
                        has_ct = True
                    else:
                        handler.send_header(k, v)
                if not has_ct:
                    handler.send_header("Content-Type", new_ct)
                handler.send_header("Referrer-Policy", "same-origin")
                if use_gz:
                    handler.send_header("Content-Encoding", "gzip")
                    handler.send_header("Vary", "Accept-Encoding")
                handler.send_header("Content-Length", str(len(new_body)))
                handler.end_headers()
                handler.wfile.write(new_body)
                handler.wfile.flush()
                return

            # Exceeded 10 MB cap mid-stream: flush already-read prefix and stream rest raw
            handler.send_response(status)
            for k, v in out_headers:
                handler.send_header(k, v)
            if ce:
                handler.send_header("Content-Encoding", ce)
            handler.send_header("Referrer-Policy", "same-origin")
            if cl_val is not None:
                handler.send_header("Content-Length", str(cl_val))
                handler.end_headers()
                if buf:
                    handler.wfile.write(bytes(buf))
                while True:
                    c = resp.read1(65536)
                    if not c:
                        reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
                        break
                    handler.wfile.write(c)
                handler.wfile.flush()
            else:
                handler.send_header("Transfer-Encoding", "chunked")
                handler.end_headers()
                if buf:
                    handler.wfile.write(f"{len(buf):x}\r\n".encode("ascii") + bytes(buf) + b"\r\n")
                _write_chunked_body(handler, resp)
                reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
            return

        # Zero-buffering pass-through (JS, JSON, binary, 206, SSE, HEAD, 204/304)
        is_sse = "text/event-stream" in ct_low
        handler.send_response(status)
        for k, v in out_headers:
            handler.send_header(k, v)
        if ce and status not in (204, 304):
            handler.send_header("Content-Encoding", ce)
        handler.send_header("Referrer-Policy", "same-origin")

        if method == "HEAD" or status in (204, 304) or (100 <= status < 200):
            if cl_val is not None and method == "HEAD":
                handler.send_header("Content-Length", str(cl_val))
            elif status not in (204, 304) and method != "HEAD":
                handler.send_header("Content-Length", "0")
            handler.end_headers()
            handler.wfile.flush()
            try:
                resp.read()
            except Exception:
                pass
            reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
            return

        if is_sse:
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("Connection", "close")
            handler.close_connection = True
            handler.end_headers()
            handler.wfile.flush()
            _stream_sse_body(handler, resp, conn=conn)
            reusable = False
            return

        if cl_val is not None:
            handler.send_header("Content-Length", str(cl_val))
            handler.end_headers()
            while True:
                c = resp.read1(65536)
                if not c:
                    reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
                    break
                handler.wfile.write(c)
            handler.wfile.flush()
            return

        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        _write_chunked_body(handler, resp)
        reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        reusable = False
    finally:
        _finish_pool_conn(pool, conn, resp, reusable)


# ---------- 1-Hop Remote Node Relay (/n/<nid>/p/...) ----------

def _handle_remote_relay(handler, method, node, remote_subpath, query):
    _set_tcp_nodelay(getattr(handler, "connection", None))
    if "instanceId" in node or "candidates" in node:
        try:
            node = handler._resolve_remote_node(node, method)
        except (ValueError, ConnectionError) as e:
            handler.close_connection = True
            _send_json_err(handler, 502, str(e))
            return
    expected = node.get("instanceId")
    node_url = (node.get("url") or "").rstrip("/")
    nu = urlsplit(node_url)
    r_scheme = (nu.scheme or "http").lower()
    r_netloc = nu.netloc
    if not r_netloc:
        _send_json_err(handler, 502, f"远端节点地址无效: {node_url}")
        return

    # remote_subpath looks like "<mount_id>" or "<mount_id>/foo/bar"
    mount_seg = remote_subpath.split("/", 1)[0]
    prefix_hdr = f"/n/{node['id']}/p/{mount_seg}"
    up_path = "/p/" + remote_subpath + (("?" + query) if query else "")

    is_ws = "websocket" in (handler.headers.get("Upgrade") or "").lower()
    if is_ws:
        r_host = (nu.hostname or "").strip("[]")
        r_port = nu.port or (443 if r_scheme == "https" else 80)
        try:
            up_sock = _open_upstream_socket(r_scheme, r_host, r_port, proxy_url=None, insecure_tls=not expected, timeout=15)
        except Exception as e:
            _send_json_err(handler, 502, f"节点 WebSocket 中继连接失败 ({node.get('name', node['id'])}): {e}")
            return
        try:
            lines = [f"GET {up_path} HTTP/1.1", f"Host: {r_netloc}", f"X-AB-Proxy-Prefix: {prefix_hdr}"]
            if expected:
                lines.append(f"{TARGET_HEADER}: {expected}")
            for k, v in handler.headers.items():
                kl = k.lower()
                if kl in ("host", "x-ab-proxy-prefix", "proxy-connection", "keep-alive", "accept-encoding"):
                    continue
                lines.append(f"{k}: {v}")
            lines.append("")
            lines.append("")
            up_sock.sendall("\r\n".join(lines).encode("latin-1"))

            status, status_line, resp_hdrs, extra = _read_raw_http_response_head(up_sock)
            out_lines = [status_line] + [f"{k}: {v}" for k, v in resp_hdrs] + ["", ""]
            handler.connection.sendall("\r\n".join(out_lines).encode("latin-1"))
            if extra:
                handler.connection.sendall(extra)
            try:
                if hasattr(handler.rfile, "peek") and handler.rfile.peek(1):
                    pre = handler.rfile.read1(65536)
                    if pre:
                        up_sock.sendall(pre)
            except Exception:
                pass
            if status == 101:
                up_sock.settimeout(None)
                handler.connection.settimeout(None)
                handler.close_connection = True
                _pump_bidirectional(handler.connection, up_sock)
            else:
                up_sock.close()
                handler.close_connection = True
        except Exception:
            try:
                up_sock.close()
            except Exception:
                pass
            handler.close_connection = True
        return

    try:
        req_body, req_len, is_stream = _prepare_client_request_body(handler)
    except Exception as e:
        _send_json_err(handler, 413, str(e))
        return

    req_hdrs = {}
    for k, v in handler.headers.items():
        kl = k.lower()
        if kl in _HOP_BY_HOP or kl in ("host", "content-length", "x-ab-proxy-prefix"):
            continue
        req_hdrs[k] = v
    req_hdrs["Host"] = r_netloc
    req_hdrs["X-AB-Proxy-Prefix"] = prefix_hdr
    if expected:
        req_hdrs[TARGET_HEADER] = expected
    if req_len is not None:
        req_hdrs["Content-Length"] = str(req_len)

    timeout = 70 if method in ("POST", "PUT", "PATCH", "DELETE") else 35
    if is_stream:
        timeout = max(timeout, 120)
    try:
        # Bypass system proxy for Tailscale inter-node calls (proxy_url=None)
        pool, conn, resp, _ = _upstream_open(
            r_scheme, r_netloc, up_path, method, req_hdrs, req_body, None, not expected, timeout
        )
    except Exception as e:
        if is_stream:
            handler.close_connection = True
        _send_json_err(handler, 502, f"远端节点网页中继不可达 ({node.get('name', node['id'])}): {e}")
        return

    reusable = False
    try:
        status = int(resp.status)
        ct = (resp.getheader("Content-Type") or "").lower()
        cl_hdr = resp.getheader("Content-Length")
        cl_val = int(cl_hdr) if (cl_hdr and cl_hdr.isdigit()) else None
        is_sse = "text/event-stream" in ct

        handler.send_response(status)
        for k, v in resp.getheaders():
            if k.lower() in _PASS_STRIP_HEADERS or k.lower() == "content-length":
                continue
            handler.send_header(k, v)
        handler.send_header("Referrer-Policy", "same-origin")

        if method == "HEAD" or status in (204, 304) or (100 <= status < 200):
            if cl_val is not None and method == "HEAD":
                handler.send_header("Content-Length", str(cl_val))
            elif status not in (204, 304) and method != "HEAD":
                handler.send_header("Content-Length", "0")
            handler.end_headers()
            handler.wfile.flush()
            try:
                resp.read()
            except Exception:
                pass
            reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
            return

        if is_sse:
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("Connection", "close")
            handler.close_connection = True
            handler.end_headers()
            handler.wfile.flush()
            _stream_sse_body(handler, resp, conn=conn)
            reusable = False
            return

        if cl_val is not None:
            handler.send_header("Content-Length", str(cl_val))
            handler.end_headers()
            while True:
                c = resp.read1(65536)
                if not c:
                    reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
                    break
                handler.wfile.write(c)
            handler.wfile.flush()
            return

        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        _write_chunked_body(handler, resp)
        reusable = (resp.getheader("Connection") or "").lower() != "close" and not resp.will_close
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        reusable = False
    finally:
        _finish_pool_conn(pool, conn, resp, reusable)


# ---------- Unified Request Dispatcher ----------

def _dispatch_local_mount(handler, method, store, mount_id, ext_scheme, ext_netloc, rest_path, query):
    mount = store.get_mount(mount_id)
    if not mount:
        _send_json_err(handler, 404, f"未找到挂载网页: {mount_id}")
        return True

    raw_prefix_hdr = (handler.headers.get("X-AB-Proxy-Prefix") or "").strip()
    prefix = raw_prefix_hdr if _PREFIX_HDR_RE.match(raw_prefix_hdr) else f"/p/{mount['id']}"
    primary_scheme, primary_netloc, entry_path = split_mount_url(mount["url"])

    # Bare /p/<id> (no trailing path/slash) redirects to entry_path (only when GET/HEAD)
    if rest_path == "" and not ext_netloc and method in ("GET", "HEAD"):
        target = prefix + (entry_path if entry_path.startswith("/") else "/" + entry_path)
        _send_redirect(handler, target)
        return True

    if ext_scheme and ext_netloc:
        if not mount.get("proxyExternal", True):
            _send_json_err(handler, 403, "此挂载网页未开启外链资源转发")
            return True
        cur_scheme = ext_scheme.lower()
        cur_netloc = ext_netloc
        cur_base_prefix = f"{prefix}/_x/{cur_scheme}/{cur_netloc}"
    else:
        cur_scheme = primary_scheme
        cur_netloc = primary_netloc
        cur_base_prefix = prefix

    path_only = rest_path or "/"
    if not path_only.startswith("/"):
        path_only = "/" + path_only
    path_qs = path_only + (("?" + query) if query else "")

    is_ws = "websocket" in (handler.headers.get("Upgrade") or "").lower()
    if is_ws:
        _handle_websocket_proxy(handler, mount, cur_scheme, cur_netloc, path_qs, prefix, cur_base_prefix)
    else:
        _handle_local_http_proxy(handler, method, mount, cur_scheme, cur_netloc, path_qs, prefix, cur_base_prefix)
    return True


def dispatch_web_proxy(handler, method, store, load_nodes_fn):
    """Route ``/p/...``, ``/n/<nid>/p/...``, and Referer-fallback requests.

    Returns True if the request was handled as a web proxy/relay request, False otherwise.
    """
    u = urlsplit(handler.path)
    path = u.path or "/"
    query = u.query or ""

    # 1. Explicit local proxy path (/p or /p/...)
    mp = _PROXY_PATH_RE.match(path)
    if mp:
        mid = mp.group(1)
        if not mid:
            _send_json_err(handler, 404, "缺少挂载 ID")
            return True
        ext_scheme, ext_netloc, rest = mp.group(2), mp.group(3), mp.group(4) or ""
        return _dispatch_local_mount(handler, method, store, mid, ext_scheme, ext_netloc, rest, query)

    # 2. Explicit remote node relay path (/n/<nid>/p/...)
    mr = _REMOTE_PROXY_PATH_RE.match(path)
    if mr:
        nid = unquote(mr.group(1))
        sub = mr.group(2) or ""
        if not sub:
            _send_json_err(handler, 404, "缺少挂载 ID")
            return True
        if nid == "local":
            mp2 = _PROXY_PATH_RE.match("/p/" + sub)
            if not mp2 or not mp2.group(1):
                _send_json_err(handler, 404, "无效挂载路径")
                return True
            return _dispatch_local_mount(
                handler, method, store, mp2.group(1), mp2.group(2), mp2.group(3), mp2.group(4) or "", query
            )
        node = next((n for n in load_nodes_fn() if n.get("id") == nid), None)
        if not node or not node.get("url"):
            _send_json_err(handler, 404, f"未知节点: {nid}")
            return True
        _handle_remote_relay(handler, method, node, sub, query)
        return True

    # 3. Referer fallback for unrewritten root-relative requests from proxied pages
    if path in ("/", "/index.html", "/sw.js", "/manifest.json", "/icon.svg"):
        return False
    ref = handler.headers.get("Referer") or ""
    host_hdr = (handler.headers.get("Host") or "").strip().lower()
    if not ref or not host_hdr:
        return False
    ru = urlsplit(ref)
    if (ru.netloc or "").strip().lower() != host_hdr:
        return False
    mref = _REFERER_PROXY_RE.match(ru.path or "")
    if not mref:
        return False

    ref_nid, ref_mid, ref_ext_scheme, ref_ext_netloc = (
        mref.group(1),
        mref.group(2),
        mref.group(3),
        mref.group(4),
    )
    ext_part = f"/_x/{ref_ext_scheme}/{ref_ext_netloc}" if (ref_ext_scheme and ref_ext_netloc) else ""

    # If a script assigned location.href='/foo' directly, redirect GET document navigations back into the prefix
    sec_dest = (handler.headers.get("Sec-Fetch-Dest") or "").lower()
    accept_hdr = (handler.headers.get("Accept") or "").lower()
    if method == "GET" and (
        sec_dest in ("document", "iframe")
        or (not sec_dest and "text/html" in accept_hdr and not handler.headers.get("X-Requested-With"))
    ):
        node_prefix = f"/n/{ref_nid}" if (ref_nid and ref_nid != "local") else ""
        target = f"{node_prefix}/p/{ref_mid}{ext_part}{path}" + (f"?{query}" if query else "")
        _send_redirect(handler, target)
        return True

    if ref_nid and ref_nid != "local":
        node = next((n for n in load_nodes_fn() if n.get("id") == ref_nid), None)
        if not node or not node.get("url"):
            return False
        sub = f"{ref_mid}{ext_part}{path}"
        _handle_remote_relay(handler, method, node, sub, query)
        return True

    return _dispatch_local_mount(handler, method, store, ref_mid, ref_ext_scheme, ref_ext_netloc, path, query)
