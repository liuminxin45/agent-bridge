"""Structured error definitions and self-healing diagnostic mapping."""


class BridgeError(Exception):
    """Structured error carrying diagnosis metadata and suggested recovery actions."""

    def __init__(
        self,
        code="INTERNAL_ERROR",
        category="internal",
        title="操作未完成",
        detail="",
        recoverable=True,
        actions=None,
        http_status=200,
    ):
        self.code = str(code or "INTERNAL_ERROR")
        self.category = str(category or "internal")
        self.title = str(title or "操作未完成")
        self.detail = str(detail or "")
        self.recoverable = bool(recoverable)
        self.actions = list(actions or [])
        self.http_status = int(http_status or 200)
        msg = self.title if not self.detail else f"{self.title}：{self.detail}"
        super().__init__(msg)

    def to_payload(self):
        return {
            "ok": False,
            "error": str(self),
            "err": {
                "code": self.code,
                "category": self.category,
                "title": self.title,
                "detail": self.detail,
                "recoverable": self.recoverable,
                "actions": self.actions,
            },
        }


def classify_exception(exc, *, agent="", node_name="", context=""):
    """Translate arbitrary backend exceptions into structured BridgeError instances."""
    if isinstance(exc, BridgeError):
        return exc

    raw = str(exc or "").strip() or exc.__class__.__name__
    low = raw.lower()
    ctx = str(context or "").lower()

    if isinstance(exc, ValueError) or "缺少" in raw or "无效" in raw or "不存在" in raw and "目录" in raw:
        return BridgeError(
            code="VALIDATION_ERROR",
            category="validation",
            title="请求参数无效",
            detail=raw[:260],
            recoverable=True,
        )

    if "workbuddy" in low or agent == "workbuddy" or exc.__class__.__name__ == "WBError":
        wb_code = getattr(exc, "code", "")
        if wb_code == "not_installed" or "未发现 workbuddy" in low:
            return BridgeError(
                code="CLIENT_NOT_INSTALLED",
                category="client",
                title="未安装 WorkBuddy 客户端",
                detail=raw[:260],
                recoverable=False,
                actions=[{"id": "recheck_health", "label": "重新检测"}],
            )
        if wb_code == "not_running" or "打开并登录 workbuddy" in low:
            return BridgeError(
                code="CLIENT_NOT_RUNNING",
                category="client",
                title="WorkBuddy 未运行",
                detail="可直接点击启动在目标电脑拉起 WorkBuddy 客户端。",
                recoverable=True,
                actions=[
                    {"id": "launch_client", "agent": agent or "workbuddy", "label": "启动 WorkBuddy"},
                    {"id": "retry", "label": "重试"},
                ],
            )
        if wb_code == "needs_login" or "登录账号" in low:
            return BridgeError(
                code="AUTH_REQUIRED",
                category="auth",
                title="WorkBuddy 需要登录",
                detail="请先在 WorkBuddy 桌面客户端完成登录，再点击重连。",
                recoverable=True,
                actions=[{"id": "refresh_wb", "label": "检查登录状态"}],
            )
        if wb_code == "uncertain":
            return BridgeError(
                code="DELIVERY_UNCERTAIN",
                category="network",
                title="WorkBuddy 已发出请求，结果待确认",
                detail="为避免重复提交，请先刷新对话查看是否已送达。",
                recoverable=True,
                actions=[{"id": "reload_conv", "label": "刷新对话"}],
            )
        if wb_code == "protocol_incompatible" or wb_code == "unavailable":
            return BridgeError(
                code="WB_PIPE_UNAVAILABLE",
                category="client",
                title="WorkBuddy 本机通道暂不可用",
                detail=raw[:260],
                recoverable=True,
                actions=[{"id": "refresh_wb", "label": "重建通道并重连"}],
            )

    if any(k in low for k in ("未找到官方 antigravity cli", "未找到 codex.exe", "agy.exe", "codex.exe")) and (
        "未找到" in raw or "not found" in low or "无法执行" in raw
    ):
        return BridgeError(
            code="CLI_NOT_FOUND",
            category="client",
            title=f"未检测到 {('Codex' if 'codex' in low else 'Antigravity')} CLI",
            detail=raw[:260],
            recoverable=True,
            actions=[{"id": "recheck_health", "label": "重新检测环境"}],
        )

    if any(k in low for k in ("already has an active writer", "thread-writer-locks", "桌面端持有")):
        return BridgeError(
            code="DESKTOP_LOCKED",
            category="lock",
            title="会话正由 Codex 桌面端持有写锁",
            detail="桥接已尽量自动入队或请在桌面端暂停后再切换/停止。",
            recoverable=True,
            actions=[{"id": "reload_conv", "label": "刷新状态"}],
        )

    if any(k in low for k in ("rate limit", "ratelimit", "usage limit", "usagelimited", "quota", "429", "insufficient_quota")):
        return BridgeError(
            code="QUOTA_EXCEEDED",
            category="quota",
            title="模型额度或频率受限",
            detail=raw[:260],
            recoverable=True,
            actions=[
                {"id": "check_quota", "label": "查看额度"},
                {"id": "retry", "label": "稍后重试"},
            ],
        )

    if any(k in low for k in ("timeout", "timed out", "超时", "不可达", "connection refused", "10061", "winerror 10060", "sse 不可用")):
        prefix = f"节点「{node_name}」" if node_name else "目标服务"
        acts = [{"id": "retry", "label": "立即重试"}]
        if node_name:
            acts.append({"id": "switch_local", "label": "切回 Home"})
        return BridgeError(
            code="NODE_UNREACHABLE" if ("不可达" in raw or "node" in ctx) else "UPSTREAM_TIMEOUT",
            category="network",
            title=f"{prefix}响应超时或连接断开",
            detail=raw[:260],
            recoverable=True,
            actions=acts,
        )

    if "会话不存在" in raw or "session not found" in low or "not found" in low and "会话" in raw:
        return BridgeError(
            code="SESSION_NOT_FOUND",
            category="session",
            title="会话不存在或尚未同步",
            detail=raw[:260],
            recoverable=True,
            actions=[{"id": "reload_list", "label": "刷新会话列表"}],
        )

    if any(k in low for k in ("unauthenticated", "unauthorized", "auth", "未登录", "permission denied")):
        return BridgeError(
            code="AUTH_REQUIRED",
            category="auth",
            title="鉴权或登录态异常",
            detail=raw[:260],
            recoverable=True,
            actions=[{"id": "recheck_health", "label": "检查健康状态"}],
        )

    return BridgeError(
        code="INTERNAL_ERROR",
        category="internal",
        title="执行过程中出现异常",
        detail=raw[:320],
        recoverable=True,
        actions=[{"id": "retry", "label": "重试"}],
    )


def err_response(exc, **kw):
    """Build standard JSON dict containing both legacy `error` and structured `err`."""
    return classify_exception(exc, **kw).to_payload()
