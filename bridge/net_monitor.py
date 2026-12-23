"""Lightweight Tailscale, host connectivity, and remote peer state-transition monitor."""

import json
import os
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import urlparse

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _find_tailscale_exe():
    for cand in ("tailscale", "tailscale.exe"):
        hit = shutil.which(cand)
        if hit:
            return hit
    for p in (
        r"C:\Program Files\Tailscale\tailscale.exe",
        r"C:\Program Files (x86)\Tailscale\tailscale.exe",
        "/usr/bin/tailscale",
        "/usr/local/bin/tailscale",
    ):
        if os.path.isfile(p):
            return p
    return ""


_TRANSIENT_CLI_STATES = ("cli_timeout", "cli_error", "probe_error", "parse_error", "unknown")


def _default_ts_timeout():
    try:
        raw = os.environ.get("AGY_TS_PROBE_TIMEOUT_S", "").strip()
        if raw:
            return max(1.0, float(raw))
    except Exception:
        pass
    return 10.0


def probe_tailscale_status(ts_exe=None, timeout=None):
    """Run ``tailscale status --json`` safely without flashing console windows."""
    if timeout is None:
        timeout = _default_ts_timeout()
    exe = ts_exe if ts_exe is not None else _find_tailscale_exe()
    if not exe:
        return {
            "installed": False,
            "ok": False,
            "backendState": "not_installed",
            "online": False,
            "ips": [],
            "relay": "",
            "dnsName": "",
            "health": [],
            "peersByIp": {},
            "error": "",
        }
    try:
        res = subprocess.run(
            [exe, "status", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(timeout),
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return {
            "installed": True,
            "ok": False,
            "backendState": "cli_timeout",
            "online": False,
            "ips": [],
            "relay": "",
            "dnsName": "",
            "health": [],
            "peersByIp": {},
            "error": f"tailscale status 超时 ({timeout}s)",
        }
    except Exception as e:
        return {
            "installed": True,
            "ok": False,
            "backendState": "cli_error",
            "online": False,
            "ips": [],
            "relay": "",
            "dnsName": "",
            "health": [],
            "peersByIp": {},
            "error": str(e)[:240],
        }

    stdout = (res.stdout or "").strip()
    stderr = (res.stderr or "").strip()
    if not stdout:
        return {
            "installed": True,
            "ok": False,
            "backendState": "cli_error",
            "online": False,
            "ips": [],
            "relay": "",
            "dnsName": "",
            "health": [],
            "peersByIp": {},
            "error": (stderr or f"exit={res.returncode}")[:240],
        }
    try:
        data = json.loads(stdout)
    except Exception as e:
        return {
            "installed": True,
            "ok": False,
            "backendState": "parse_error",
            "online": False,
            "ips": [],
            "relay": "",
            "dnsName": "",
            "health": [],
            "peersByIp": {},
            "error": f"JSON 解析失败: {e}",
        }

    bstate = str(data.get("BackendState") or "unknown")
    self_n = data.get("Self") or {}
    online = bool(self_n.get("Online")) and (bstate == "Running")
    ips = [str(x) for x in (self_n.get("TailscaleIPs") or []) if x]
    relay = str(self_n.get("Relay") or "")
    dns_name = str(self_n.get("DNSName") or "").rstrip(".")
    health = sorted({str(h).strip() for h in (data.get("Health") or []) if str(h or "").strip()})

    peers_by_ip = {}
    for _, pv in (data.get("Peer") or {}).items():
        if not isinstance(pv, dict):
            continue
        p_info = {
            "host": str(pv.get("HostName") or ""),
            "dnsName": str(pv.get("DNSName") or "").rstrip(".").lower(),
            "online": bool(pv.get("Online")),
            "relay": str(pv.get("Relay") or ""),
            "curAddr": str(pv.get("CurAddr") or ""),
            "active": bool(pv.get("Active")),
        }
        for ip in (pv.get("TailscaleIPs") or []):
            if ip:
                peers_by_ip[str(ip)] = p_info
        if p_info["dnsName"]:
            peers_by_ip[p_info["dnsName"]] = p_info
        if p_info["host"]:
            peers_by_ip[p_info["host"].lower()] = p_info

    return {
        "installed": True,
        "ok": res.returncode == 0 and (bstate != "Running" or isinstance(self_n.get("Online"), bool)),
        "backendState": bstate,
        "online": online,
        "ips": ips,
        "relay": relay,
        "dnsName": dns_name,
        "health": health,
        "peersByIp": peers_by_ip,
        "error": stderr[:240] if (res.returncode != 0 and not online) else "",
    }


def probe_host_network():
    """Zero-packet OS route probe plus proxy NO_PROXY bypass sanity check."""
    local_ip = ""
    err_str = ""
    online = False
    for target in ("1.1.1.1", "8.8.8.8"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(1.0)
            sock.connect((target, 53))
            local_ip = sock.getsockname()[0]
            online = True
            err_str = ""
            break
        except OSError as e:
            err_str = str(e)[:200]
        finally:
            try:
                sock.close()
            except Exception:
                pass

    http_proxy = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or ""
    https_proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    proxy_active = bool(http_proxy.strip() or https_proxy.strip())
    no_proxy = (os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or "").lower()
    bypass_ok = True
    if proxy_active:
        bypass_ok = ("100.64.0.0/10" in no_proxy) or (".ts.net" in no_proxy) or ("*" in no_proxy)

    return {
        "online": online,
        "localIp": local_ip,
        "proxyActive": proxy_active,
        "tailscaleBypassOk": bypass_ok,
        "error": err_str,
    }


class NetworkMonitor:
    """Periodic state-transition monitor emitting concise network/Tailscale logs."""

    def __init__(self, logger, load_nodes_fn=None, interval_s=None, probe_ts_fn=None, probe_host_fn=None):
        self.logger = logger
        self._load_nodes_fn = load_nodes_fn
        try:
            raw_iv = os.environ.get("AGY_NET_MONITOR_INTERVAL_S", "").strip()
            self.interval_s = max(1.0, float(raw_iv)) if raw_iv else (float(interval_s) if interval_s else 20.0)
        except Exception:
            self.interval_s = 20.0
        self._probe_ts_fn = probe_ts_fn or probe_tailscale_status
        self._probe_host_fn = probe_host_fn or probe_host_network

        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._thread = None
        self._last_prune_mono = time.monotonic()

        self._host_inited = False
        self._host_online = True
        self._host_local_ip = ""
        self._host_down_since = 0.0
        self._proxy_warned = False

        self._ts_inited = False
        self._ts_installed = None
        self._observed_state = self._ts_state = ""
        self._ts_online = False
        self._ts_ip = ""
        self._ts_relay = ""
        self._ts_health = []
        self._ts_down_since = 0.0
        self._ts_updated_ms = 0
        self._negative_samples = 0
        self._condition = "unknown"

        self._peer_states = {}  # nid -> {"online": bool, "down_since": float, "relay": str, "curAddr": str}

    def check_once(self):
        """Run one host + Tailscale + remote peer probe cycle and log transitions only."""
        now_mono = time.monotonic()
        now_ms = int(time.time() * 1000)

        # 1. Host network + proxy bypass check
        try:
            host_info = self._probe_host_fn() or {}
        except Exception as e:
            host_info = {"online": False, "localIp": "", "proxyActive": False, "tailscaleBypassOk": True, "error": str(e)}

        h_online = bool(host_info.get("online"))
        h_ip = str(host_info.get("localIp") or "")
        h_err = str(host_info.get("error") or "")
        proxy_bad = bool(host_info.get("proxyActive") and not host_info.get("tailscaleBypassOk", True))

        with self._lock:
            first_host = not self._host_inited
            prev_h_online = self._host_online
            prev_proxy_warned = self._proxy_warned
            self._host_inited = True
            self._host_online = h_online
            self._host_local_ip = h_ip
            self._proxy_warned = proxy_bad
            if not h_online and self._host_down_since <= 0.0:
                self._host_down_since = now_mono

        if first_host:
            if not h_online:
                self.logger.warn("network", "network.host_offline", err=h_err)
            if proxy_bad:
                self.logger.warn("network", "network.proxy_no_bypass", detail="HTTP(S)_PROXY 未对 100.64.0.0/10 / .ts.net 放行 NO_PROXY")
        else:
            if prev_h_online and not h_online:
                self.logger.error("network", "network.host_offline", err=h_err)
            elif (not prev_h_online) and h_online:
                with self._lock:
                    ds = round(now_mono - self._host_down_since, 1) if self._host_down_since > 0 else None
                    self._host_down_since = 0.0
                self.logger.info("network", "network.host_online", local_ip=h_ip, down_s=ds)
            if (not prev_proxy_warned) and proxy_bad:
                self.logger.warn("network", "network.proxy_no_bypass", detail="HTTP(S)_PROXY 未对 100.64.0.0/10 / .ts.net 放行 NO_PROXY")

        # 2. Tailscale status + peer reachability check
        try:
            ts = self._probe_ts_fn() or {}
        except Exception as e:
            ts = {"installed": True, "ok": False, "backendState": "probe_error", "online": False, "ips": [], "relay": "", "health": [], "peersByIp": {}, "error": str(e)}

        ts_inst = bool(ts.get("installed"))
        ts_state = str(ts.get("backendState") or "unknown")
        ts_online = bool(ts.get("online")) and ts_state == "Running"
        ts_ips = list(ts.get("ips") or [])
        ts_ipv4 = next((x for x in ts_ips if ":" not in x), ts_ips[0] if ts_ips else "")
        ts_relay = str(ts.get("relay") or "")
        ts_health = sorted({str(h).strip() for h in (ts.get("health") or []) if str(h or "").strip()})
        ts_err = str(ts.get("error") or "")

        remote_nodes = []
        if self._load_nodes_fn:
            try:
                remote_nodes = [n for n in (self._load_nodes_fn() or []) if isinstance(n, dict) and n.get("url")]
            except Exception:
                remote_nodes = []

        if not ts_inst:
            with self._lock:
                first_not_inst = (self._ts_installed is None)
                self._ts_inited = True
                self._ts_installed = False
                self._observed_state = self._ts_state = "not_installed"
                self._ts_online = False
                self._negative_samples = 0
                self._condition = "not_installed"
                self._peer_states.clear()
                self._ts_updated_ms = now_ms
            if first_not_inst and remote_nodes:
                self.logger.warn("network", "network.tailscale_missing", remote_nodes=len(remote_nodes))
        else:
            # Failed CLI probes cannot confirm loss of connectivity.
            with self._lock:
                previous = self._condition
                if ts_state in _TRANSIENT_CLI_STATES or ts.get("ok") is False:
                    condition = "timeout" if ts_state == "cli_timeout" else "unknown"
                    self._negative_samples = 0
                elif ts_online or ts_state in ("Stopped", "NeedsLogin", "NeedsMachineAuth"):
                    condition = "online" if ts_online else "offline"
                    self._negative_samples = 0
                else:
                    self._negative_samples += 1
                    condition = "offline" if self._negative_samples >= 3 else "reconnecting"
                self._condition = condition
                self._ts_updated_ms = now_ms
                skip_ts_transition = condition not in ("online", "offline")
                self._observed_state = ts_state
                if not skip_ts_transition:
                    first_ts = (not self._ts_inited) or (self._ts_installed is False)
                    prev_state = self._ts_state
                    prev_online = self._ts_online
                    prev_ip = self._ts_ip
                    prev_relay = self._ts_relay
                    prev_health = list(self._ts_health)
                    self._ts_inited = True
                    self._ts_installed = True
                    self._ts_state = ts_state
                    self._ts_online = ts_online
                    self._ts_ip = ts_ipv4
                    self._ts_relay = ts_relay
                    self._ts_health = ts_health
                    self._ts_updated_ms = now_ms
                    if not ts_online and self._ts_down_since <= 0.0:
                        self._ts_down_since = now_mono

            if skip_ts_transition:
                if previous != condition:
                    self.logger.warn("network", "network.tailscale_" + condition, backend=ts_state, err=ts_err)
            elif first_ts:
                lvl = "INFO" if (ts_online and not ts_health) else "WARN"
                self.logger.log(
                    lvl, "network", "network.tailscale_baseline",
                    state=ts_state, online=ts_online, ip=ts_ipv4, relay=ts_relay,
                    health=ts_health, configured_peers=len(remote_nodes), err=ts_err,
                )
            else:
                state_changed = (prev_state != ts_state) or (prev_online != ts_online)
                if state_changed:
                    if prev_online and not ts_online:
                        self.logger.error(
                            "network", "network.tailscale_offline",
                            from_state=prev_state, to_state=ts_state, online=False,
                            health=ts_health, err=ts_err,
                        )
                    elif (not prev_online) and ts_online:
                        with self._lock:
                            ds = round(now_mono - self._ts_down_since, 1) if self._ts_down_since > 0 else None
                            self._ts_down_since = 0.0
                        self.logger.info(
                            "network", "network.tailscale_online",
                            from_state=prev_state, to_state=ts_state, ip=ts_ipv4,
                            relay=ts_relay, down_s=ds,
                        )
                    elif not ts_online:
                        self.logger.warn(
                            "network", "network.tailscale_state_changed",
                            from_state=prev_state, to_state=ts_state, online=ts_online,
                            health=ts_health, err=ts_err,
                        )

                if ts_health != prev_health:
                    added = [h for h in ts_health if h not in prev_health]
                    if ts_health:
                        self.logger.warn("network", "network.tailscale_health", health=ts_health, added=added or None)
                    elif prev_health:
                        self.logger.info("network", "network.tailscale_health_cleared")

                if prev_ip and ts_ipv4 and prev_ip != ts_ipv4:
                    self.logger.warn("network", "network.tailscale_ip_changed", from_ip=prev_ip, to_ip=ts_ipv4)

                if ts_online and prev_relay and ts_relay and prev_relay != ts_relay:
                    self.logger.log(
                        "INFO", "network", "network.tailscale_relay_changed",
                        from_relay=prev_relay, to_relay=ts_relay,
                        dedupe_key="ts_relay", cooldown_s=60.0,
                    )

        if ts_inst and ts_online and condition == "online":
            # Match configured remote node hosts against Tailscale peers
            peers_by_ip = ts.get("peersByIp") or {}
            active_nids = set()
            for n in remote_nodes:
                nid = str(n.get("id") or "")
                nname = str(n.get("name") or nid)
                host = (urlparse(str(n.get("url") or "")).hostname or "").strip().rstrip(".").lower()
                if not nid or not host:
                    continue
                pinfo = peers_by_ip.get(host)
                if pinfo is None:
                    continue
                active_nids.add(nid)
                p_online = bool(pinfo.get("online"))
                p_relay = str(pinfo.get("relay") or "")
                p_cur = str(pinfo.get("curAddr") or "")

                with self._lock:
                    prev_p = self._peer_states.get(nid)
                    down_since = float((prev_p or {}).get("down_since") or 0.0)
                    if not p_online and down_since <= 0.0:
                        down_since = now_mono
                    self._peer_states[nid] = {
                        "online": p_online,
                        "down_since": down_since,
                        "relay": p_relay,
                        "curAddr": p_cur,
                    }

                if prev_p is None:
                    if ts_online and not p_online:
                        self.logger.warn("network", "network.tailscale_peer_offline", node=nid, name=nname, host=host, relay=p_relay)
                else:
                    if prev_p["online"] and not p_online:
                        self.logger.warn("network", "network.tailscale_peer_offline", node=nid, name=nname, host=host, relay=p_relay)
                    elif (not prev_p["online"]) and p_online:
                        ds = round(now_mono - prev_p["down_since"], 1) if prev_p.get("down_since") else None
                        with self._lock:
                            if nid in self._peer_states:
                                self._peer_states[nid]["down_since"] = 0.0
                        self.logger.info(
                            "network", "network.tailscale_peer_online",
                            node=nid, name=nname, host=host, relay=p_relay, cur_addr=p_cur, down_s=ds,
                        )
            with self._lock:
                for stale_nid in list(self._peer_states.keys()):
                    if stale_nid not in active_nids:
                        self._peer_states.pop(stale_nid, None)

        if (now_mono - self._last_prune_mono) >= 3600.0:
            self._last_prune_mono = now_mono
            try:
                self.logger.prune_expired()
            except Exception:
                pass

    def snapshot(self):
        with self._lock:
            condition = self._condition
            if self._ts_updated_ms and time.time()*1000 - self._ts_updated_ms > max(60000, self.interval_s*3000):
                condition = "timeout"
            return {
                "hostOnline": self._host_online if self._host_inited else None,
                "localIp": self._host_local_ip,
                "tailscale": {
                    "installed": self._ts_installed,
                    "backendState": self._observed_state,
                    "status": condition,
                    "online": self._ts_online if condition in ("online", "offline", "not_installed") else None,
                    "ip": self._ts_ip,
                    "relay": self._ts_relay,
                    "health": list(self._ts_health),
                    "updatedMs": self._ts_updated_ms,
                },
                "peers": {
                    k: {"online": v["online"], "relay": v["relay"], "curAddr": v["curAddr"]}
                    for k, v in self._peer_states.items() if condition == "online"
                },
            }

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_ev.clear()

            def _loop():
                while not self._stop_ev.is_set():
                    try:
                        self.check_once()
                    except Exception:
                        pass
                    if self._stop_ev.wait(self.interval_s):
                        break

            self._thread = threading.Thread(target=_loop, name="net-monitor", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop_ev.set()
