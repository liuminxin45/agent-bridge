"""Read-only, rate-limited path evidence. Never proxy a URL supplied by a browser."""
import ipaddress
import os
import re
import subprocess
import threading
import time
from urllib.parse import urlsplit

from .net_monitor import CREATE_NO_WINDOW, _find_tailscale_exe, probe_tailscale_status

_lock = threading.Lock()
_sample = {}
_busy = False


def active_routes(status_text):
    """Only an active transport in 'tailscale status' is evidence. Relay preference isn't."""
    routes = {}
    for line in status_text.splitlines():
        fields = line.split()
        if not fields:
            continue
        try:
            address = str(ipaddress.ip_address(fields[0]))
        except ValueError:
            continue
        mode = re.search(r"\bactive;\s+(direct|relay|peer-relay)\s+", line)
        if mode:
            routes[address] = "direct" if mode.group(1) == "direct" else "relay"
    return routes


def desktop_url(candidate, dns):
    expected = (dns or "").lower().rstrip(".")
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+\.ts\.net", expected):
        return ""
    url = "https://" + expected + ":7443"
    return url if (candidate or "").strip().lower() in (url, url + "/") else ""


def _cli(args):
    try:
        result = subprocess.run(args, capture_output=True, timeout=4, text=True, encoding="utf8",
                                errors="replace", creationflags=CREATE_NO_WINDOW)
        return result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _collect():
    global _sample, _busy
    snapshot = {}
    try:
        exe = _find_tailscale_exe()
        if not exe:
            return
        status = probe_tailscale_status(exe, timeout=4)
        if not status.get("online"):
            return
        ips = status.get("ips", [])
        snapshot["address"] = next((ip for ip in ips if ":" not in ip), "")
        routes = active_routes(_cli([exe, "status"]))
        for ip, mode in list(routes.items()):
            peer = status.get("peersByIp", {}).get(ip, {})
            for alias in ("dnsName", "host"):
                if peer.get(alias):
                    routes[peer[alias].lower()] = mode
        snapshot.update(routes=routes, sampled=int(time.time() * 1000))
        cli = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "TailRemote", "tailremote.com")
        if os.name == "nt" and os.path.isfile(cli):
            snapshot["desktop"] = desktop_url(_cli([cli, "url"]), status.get("dnsName"))
    finally:
        with _lock:
            _sample = dict(snapshot, checked=time.monotonic())
            _busy = False


def describe(client_ip, nodes, port):
    """Respond immediately even if the Tailscale CLI is unavailable or slow."""
    global _busy
    with _lock:
        sample = _sample
        age = time.monotonic() - sample.get("checked", -100)
        if age >= 15 and not _busy:
            _busy = True
            threading.Thread(target=_collect, daemon=True, name="workbench-sample").start()
        busy = _busy
    if age > 40:
        sample = {}
    routes = sample.get("routes", {})
    targets = {}
    for node in nodes:
        if node.get("url"):
            host = urlsplit(node["url"]).hostname or ""
            targets[node["id"]] = routes.get(host.rstrip(".").lower(), "unknown")
    addr = sample.get("address")
    return {
        "ok": True,
        "refreshing": busy,
        "sampled": sample.get("sampled"),
        "entryPath": routes.get(client_ip.removeprefix("::ffff:"), "unknown"),
        "targets": targets,
        "desktop": sample.get("desktop") or "",
        "mobile": f"http://{addr}:{int(port)}/" if addr else "",
    }
