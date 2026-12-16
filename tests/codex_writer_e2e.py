"""Opt-in cross-process check. Run: python tests/codex_writer_e2e.py PATH_TO_CODEX_EXE

Only the model is simulated. A real app-server holds the thread and must take
both messages from a second process without any manual queue/start request.
"""

import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls += 1
        n = self.server.calls
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(kind, **body):
            data = json.dumps({"type": "response." + kind, **body})
            self.wfile.write(f"data: {data}\n\n".encode())
            self.wfile.flush()

        response_id = f"resp_{n}"
        emit("created", response={"id": response_id})
        if n == 2:
            # Keep an actual desktop turn busy while a second message arrives.
            self.server.started.set()
            self.server.resume.wait(45)
        emit("output_item.done", item={
            "type": "message", "role": "assistant", "id": f"msg_{n}",
            "content": [{"type": "output_text", "text": f"reply {n}"}],
        })
        emit("completed", response={
            "id": response_id, "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        })


def isolate(root, executable, port):
    source = Path(__file__).resolve().parents[1]
    for name in ("agy_bridge.py", "attachments.py"):
        shutil.copyfile(source / name, root / name)
    shutil.copytree(source / "bridge", root / "bridge", ignore=shutil.ignore_patterns("__pycache__"))
    home = root / ".codex"
    home.mkdir()
    (home / "config.toml").write_text(
        'model_provider = "fixture"\nmodel = "gpt-5"\n'
        '[model_providers.fixture]\nname = "fixture"\nwire_api = "responses"\n'
        f'base_url = "http://127.0.0.1:{port}/v1"\n'
        'request_max_retries = 0\nstream_max_retries = 0\n',
        encoding="utf-8",
    )
    # This script runs in its own process. Keep even late worker threads in
    # the isolated environment until exit, including on a failed assertion.
    for key in list(os.environ):
        if key.upper() not in {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "LANG", "LC_ALL"}:
            del os.environ[key]
    os.environ.update(
        HOME=str(root), USERPROFILE=str(root), APPDATA=str(root), LOCALAPPDATA=str(root),
        TEMP=str(root), TMP=str(root), CODEX_HOME=str(home), CODEX_EXE=executable,
        OPENAI_API_KEY="local-test-only", GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0",
        HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1",
    )
    os.chdir(root)
    sys.path.insert(0, str(root))
    original = subprocess.Popen.__init__
    try:
        import agy_bridge as bridge
    finally:
        subprocess.Popen.__init__ = original
    if Path(bridge.CODEX_HOME) != home or Path(bridge.HERE) != root or bridge.resolve_codex_exe() != executable:
        raise RuntimeError("Refusing to run outside isolated Bridge and Codex homes")
    return bridge


def wait_until(predicate, description, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.25)
    raise AssertionError(f"Timed out waiting for {description}")


def seed(bridge, owner):
    started = owner("thread/start", {
        "cwd": bridge.HERE, "approvalPolicy": "never", "sandbox": "read-only", "ephemeral": False,
    })
    if started["modelProvider"] != "fixture":
        raise RuntimeError("Refusing to use a non-fixture model provider")
    tid = started["thread"]["id"]
    owner("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "seed", "text_elements": []}]})
    wait_until(lambda: completed(owner, tid, 1), "seed turn")
    assert bridge._codex_writer_lock_held(tid)
    assert bridge.codex_transcript(tid)["live"] == "idle"
    return tid


def completed(owner, tid, count):
    turns = owner("thread/read", {"threadId": tid, "includeTurns": True})["thread"]["turns"]
    return len(turns) == count and all(turn["status"] == "completed" for turn in turns)


def check(bridge, owner, server):
    import attachments

    tid = seed(bridge, owner)

    def submit(text, mid, files=None):
        first = bridge.codex_send(tid, text, mid=mid, attachments=files)
        again = bridge.codex_send(tid, text, mid=mid, attachments=files)
        for result in (first, again):
            assert result["transport"] == "codex-queue" and not result.get("deliveryUnknown"), result
            assert result["submission"]["mid"] == mid
        assert first["submission"]["queueItemId"] == again["submission"]["queueItemId"]
        assert first["submission"]["queueItemId"].startswith("cxq_")
        assert not bridge._turn_q().list_items("codex", tid)

    print("Desktop idle with writer lock", flush=True)
    try:
        submit("测试", "test-1")
        assert server.started.wait(30), "Desktop did not consume the idle submission"
        wait_until(lambda: bridge.codex_transcript(tid)["liveSource"] == "desktop", "desktop activity")
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        image = attachments.save_attachment("pixel.png", "image/png", png)["id"]
        submit("测试图片", "test-2", [image])
        queued = owner("thread/queue/list", {"threadId": tid})["data"]
        assert len(queued) == 1
        assert any(block["type"] in ("image", "localImage") for block in queued[0]["input"])
        item = bridge._codex_native_queue_items(tid)[0]
        assert item["canEdit"] and not item["canStart"] and item["attachments"] == [image]
        bridge._codex_native_queue_action(tid, "edit", {
            "itemId": item["id"], "expectedUpdatedAt": item["updatedAt"],
            "content": "修改后图片", "attachments": [image],
        })
        submit("随后取消", "test-cancel")
        last = bridge._codex_native_queue_items(tid)[-1]
        assert last["mid"] == "test-cancel"
        bridge._codex_native_queue_action(tid, "remove", {"itemId": last["id"]})
        assert len(bridge._codex_native_queue_items(tid)) == 1
        print("Desktop busy, one pending image message after duplicate send", flush=True)
    finally:
        server.resume.set()
    wait_until(lambda: completed(owner, tid, 3), "owner to finish all three turns")
    wait_until(lambda: not bridge.codex_transcript(tid)["pendingUserMessages"], "receipt reconciliation")
    result = bridge.codex_transcript(tid)
    assert result["live"] == "idle"
    users = [m for m in result["messages"] if m["role"] == "user"]
    assert [m["text"] for m in users] == ["seed", "测试", "修改后图片"]
    assert [m["submissionMid"] for m in users[1:]] == ["test-1", "test-2"]
    assert [a["id"] for a in users[-1]["attachments"]] == [image]
    assert not owner("thread/queue/list", {"threadId": tid})["data"]
    assert server.calls == 3
    print("PASS: 3 completed turns, 2 distinct receipts, 1 image, empty queues")


def check_restart(bridge, owner, server):
    from bridge import turn_queue

    tid = seed(bridge, owner)
    prior_calls = server.calls
    bridge._turn_q().enqueue("codex", tid, text="升级前排队", mid="legacy")
    # Discard the previous process's in-memory queue and read it from disk.
    turn_queue._GLOBAL_TURN_QUEUE = None
    assert [item["mid"] for item in bridge._turn_q().list_items("codex", tid)] == ["legacy"]
    bridge._resume_codex_queues()
    bridge._resume_codex_queues()
    wait_until(lambda: completed(owner, tid, 2), "owner to consume the pre-upgrade queue")
    wait_until(lambda: not bridge.codex_transcript(tid)["pendingUserMessages"], "recovered receipt")
    receipts = bridge._codex_submissions(tid)
    assert len(receipts) == 1 and receipts[0]["queueItemId"].startswith("cxq_")
    transcript = bridge.codex_transcript(tid)
    users = [m for m in transcript["messages"] if m["role"] == "user"]
    assert [m["text"] for m in users] == ["seed", "升级前排队"]
    assert users[1]["submissionMid"] == "legacy"
    assert not bridge._queue_state_dict("codex", tid)["queuedMessages"]
    assert not owner("thread/queue/list", {"threadId": tid})["data"]
    assert server.calls == prior_calls + 1
    print("PASS: pre-upgrade queue restored from disk and consumed exactly once")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("codex_exe", type=Path)
    executable = str(parser.parse_args().codex_exe.resolve(strict=True))
    if not __debug__:
        parser.error("Run without -O to enable the checks")
    original_cwd = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="bridge-writer-") as temp, ResponsesServer() as server:
        try:
            bridge = isolate(Path(temp), executable, server.server_port)
            from bridge.codex_native_queue import _connection

            try:
                with _connection(executable, dict(os.environ), 120) as owner:
                    check(bridge, owner, server)
                    check_restart(bridge, owner, server)
                    tid = seed(bridge, owner)
                    previous = server.calls
                    bridge.codex_send(tid, "接续执行", mid="handoff")
                # Close the owner before the scheduled native pickup.
                def handed_off():
                    result = bridge.codex_transcript(tid)
                    return (len(result["messages"]) == 4 and not result["pendingUserMessages"]
                            and result["live"] == "idle" and not bridge._codex_writer_lock_held(tid))
                wait_until(handed_off, "native queue handoff after owner exit")
                assert server.calls == previous + 1
                assert not bridge._queue_state_dict("codex", tid)["queuedMessages"]
                print("PASS: handoff after owner exit consumed once")
            finally:
                bridge._restart_state["restarting"] = True
        finally:
            os.chdir(original_cwd)


class ResponsesServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Responses)
        self.calls = 0
        self.started = threading.Event()
        self.resume = threading.Event()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def __exit__(self, *args):
        self.shutdown()
        super().__exit__(*args)


if __name__ == "__main__":
    main()
