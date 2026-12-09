"""Agent Bridge 3.0 modular core package (stdlib-only)."""

from .errors import BridgeError, classify_exception, err_response
from .wal import atomic_json_save, safe_json_load, StreamWAL
from .http_pool import pool_request
from .events import EventBus, get_event_bus
from .interactions import PendingInteractionManager, get_interaction_manager
from .sync import compute_ver, apply_delta_transcript, SseReplayBuffer, get_sse_buffer
from .web_proxy import (
    WebMountStore,
    dispatch_web_proxy,
    get_web_mount_store,
    normalize_mount_url,
    probe_mount_url,
    resolve_proxy_for_url,
)
from .updater import (
    UpdateManager,
    get_local_version,
    get_update_manager,
    get_version_info,
    is_newer_version,
    parse_semver,
)

from .quota import compute_quota_pace_percent, fetch_agy_quota, fetch_codex_quota
from .turn_queue import TurnQueueManager, get_turn_queue
from .diag_log import DiagLogger, init_diag_logger, get_diag_logger, diag_log
from .net_monitor import NetworkMonitor, probe_tailscale_status, probe_host_network

__all__ = [
    "BridgeError",
    "classify_exception",
    "err_response",
    "atomic_json_save",
    "safe_json_load",
    "StreamWAL",
    "pool_request",
    "EventBus",
    "get_event_bus",
    "PendingInteractionManager",
    "get_interaction_manager",
    "compute_ver",
    "apply_delta_transcript",
    "SseReplayBuffer",
    "get_sse_buffer",
    "WebMountStore",
    "dispatch_web_proxy",
    "get_web_mount_store",
    "normalize_mount_url",
    "probe_mount_url",
    "resolve_proxy_for_url",
    "UpdateManager",
    "get_local_version",
    "get_update_manager",
    "get_version_info",
    "is_newer_version",
    "parse_semver",
    "compute_quota_pace_percent",
    "fetch_agy_quota",
    "fetch_codex_quota",
    "TurnQueueManager",
    "get_turn_queue",
    "DiagLogger",
    "init_diag_logger",
    "get_diag_logger",
    "diag_log",
    "NetworkMonitor",
    "probe_tailscale_status",
    "probe_host_network",
]
