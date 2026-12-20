"""Read-only smoke checks for a staged server or a graceful production cutover."""
import argparse
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import time
import uuid


def get(port, path):
    conn = HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.request("GET", path, headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache"})
        res = conn.getresponse()
        data = res.read()
        if res.status != 200:
            raise ValueError(f"{path.split('?')[0]} HTTP {res.status}")
        return data
    finally:
        conn.close()


def verify(port, version, prev_pid=0, desktop=False):
    def request(path):
        data = json.loads(get(port, path))
        if not data.get("ok"):
            raise ValueError(f"{path.split('?')[0]} failed")
        return data

    status = request("/api/admin/status")
    if status["version"] != version or status["pid"] == prev_pid:
        raise ValueError("等待旧进程排空")
    checks = ["进程版本"]
    idx = get(port, "/").decode("utf-8")
    for name in ("remote.js", "remote.css", "inbox.js", "inbox.css", "main.js", "uploads.js", "flow.css", "flow.js", "workbench.js", "workbench.css", "webhooks.js", "composer.css", "notifications.css", "applications.css"):
        match = re.search(r"/static/app/" + re.escape(name) + r"\?v=[0-9.]+", idx)
        if not match or len(get(port, match.group())) < 100:
            raise ValueError("静态文件缺失 " + name)
    if (b"BridgeQR" not in get(port, "/static/qr.js") or b"remote.js" not in get(port, "/sw.js")
            or b"self.onmessage" not in get(port, "/static/sha256-worker.js")):
        raise ValueError("二维码或离线资源未更新")
    if b"ABUI" not in get(port, "/static/ui-kit.html"):
        raise ValueError("组件库加载失败")
    checks.append("静态资源与组件库")
    conn = HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.request("POST", "/api/reading", json.dumps({"op":"list","profile":uuid.uuid4().hex + uuid.uuid4().hex}),
                     {"Content-Type":"application/json"})
        r = json.loads(conn.getresponse().read())
        if not r.get("ok") or r.get("records") != []:
            raise ValueError("阅读记录隔离检查失败")
    finally:
        conn.close()
    checks.append("独立阅读记录")
    data = request("/api/workbench")
    for _ in range(10):
        if not data.get("refreshing"):
            break
        time.sleep(0.75)
        data = request("/api/workbench")
    if not {"entryPath", "targets"} <= set(data):
        raise ValueError("设备诊断响应格式错误")
    checks.append("连接诊断")
    if desktop and not (data.get("mobile") and data.get("desktop")):
        raise ValueError("未识别 TailRemote 或手机入口")
    if data.get("desktop"):
        checks.append("TailRemote 入口")
    if not isinstance(request("/api/interactions?inbox=1").get("notifications"), list):
        raise ValueError("待处理响应格式错误")
    checks.append("待处理与通知")
    tag = uuid.uuid4().hex
    if request("/api/send-status?agent=codex&id=smoke&mid=" + tag).get("status") != "missing":
        raise ValueError("发送回执查询异常")
    checks.append("发送回执")
    if request("/api/upload-status?uid=" + tag).get("found") is not False:
        raise ValueError("附件回执查询异常")
    checks.append("附件回执")
    return f"v{version} 进程 {status['pid']} 已通过检查\n\n" + "\n".join("- " + s for s in checks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--previous", type=int, default=0)
    ap.add_argument("--version", required=True)
    ap.add_argument("--wait", type=int, default=0)
    ap.add_argument("--desktop", action="store_true")
    ap.add_argument("--report", type=Path)
    args = ap.parse_args()
    deadline = time.monotonic() + args.wait

    def report(text):
        if args.report:
            temp = args.report.with_suffix(".part")
            temp.write_text("# Agent Bridge 上线验收\n\n" + text + "\n", encoding="utf-8")
            temp.replace(args.report)
        else:
            print(text)

    report("等待旧进程排空并验证新版本。")
    while True:
        try:
            result = verify(args.port, args.version, args.previous, args.desktop)
        except Exception as exc:
            if time.monotonic() >= deadline:
                report("未通过检查，" + str(exc)[:200])
                raise
            time.sleep(4)
        else:
            report(result)
            break


if __name__ == "__main__":
    main()
