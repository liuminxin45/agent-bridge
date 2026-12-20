"""Run explicitly: python tests/codex_review_e2e.py PATH_TO_CODEX_EXE.

The real CLI talks only to a local model fixture. The test rejects its synthetic
permission prompt, then verifies that the policy survives a thread resume.
"""
import argparse
import json
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from codex_writer_e2e import Responses, ResponsesServer, isolate, wait_until


class RequestApproval(Responses):
    def do_POST(self):
        if self.server.calls or self.path != "/v1/responses":
            return super().do_POST()
        received = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        tools = {item.get("name") for item in received["tools"]}
        if "exec_command" not in tools:
            self.send_error(400, "CLI does not offer exec_command")
            return
        self.server.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(kind, **data):
            payload = json.dumps({"type": "response." + kind, **data})
            self.wfile.write(f"data: {payload}\n\n".encode())
            self.wfile.flush()

        emit("created", response={"id": "r1"})
        emit("output_item.done", item={
            "type": "function_call", "id": "f1", "call_id": "c1", "name": "exec_command",
            "arguments": json.dumps({"cmd": "Get-Date", "sandbox_permissions": "require_escalated",
                                     "justification": "Mock client must reject this request"}),
        })
        emit("completed", response={"id": "r1", "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}})


def check(bridge):
    draft = bridge.codex_create_session(bridge.HERE)
    mode = bridge._codex_review_mode(draft["id"], {"enabled": True, "confirmed": True, "version": "initial"})
    assert mode["enabled"]
    result = bridge.codex_send(draft["id"], "test approval", mid="test-request-1")
    tid = result["id"]
    manager = bridge._ix_mgr()

    def finished():
        return not bridge._codex_is_running(tid) and not bridge._codex_writer_lock_held(tid)

    wait_until(lambda: manager.list_pending(tid) or finished(), "approval request", 20)
    rec, = manager.list_pending(tid, include_review=True)
    assert rec["kind"] == "permission" and rec["review"]["canApprove"]
    assert "Get-Date" in str(rec["review"]["command"])
    response = manager.respond(rec["interactionId"], action="reject", expected=rec)
    assert response["live_delivered"] and not response["fallback_text"]
    wait_until(finished, "rejection consumed", 20)
    assert bridge._codex_review_mode(tid)["enabled"]
    bridge.codex_send(tid, "resume", mid="test-request-2")
    wait_until(finished, "resume", 20)
    assert bridge._codex_review_mode(tid)["enabled"]
    print("PASS: Codex app-server approval, denial, draft promotion and protected resume")

    draft = bridge.codex_create_session(bridge.HERE)
    bridge._codex_prefs_set(draft["id"], {"reviewPolicy": "readonly"})
    with patch.object(bridge, "_verify_codex_review", wraps=bridge._verify_codex_review) as verified:
        tid = bridge.codex_send(draft["id"], "read-only review", mid="test-read-1")["id"]
        wait_until(finished, "read-only thread/start and turn/start", 20)
        assert bridge._codex_review_mode(tid)["readOnly"]
        bridge.codex_send(tid, "resume read-only", mid="test-read-2")
        wait_until(finished, "read-only thread/resume", 20)
        assert verified.call_count == 2
        for call in verified.call_args_list:
            policy = call.args[0]["result"]
            assert policy["approvalPolicy"] == "never"
            assert policy["sandbox"]["type"] == "readOnly" and not policy["sandbox"].get("networkAccess")
    try:
        bridge._codex_review_mode(tid, {"enabled": False, "confirmed": True, "version": "initial"})
    except ValueError:
        pass
    else:
        raise AssertionError("Read-only review must not be escalated")
    print("PASS: real Codex read-only start, resume and rejection of permission upgrade")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("codex_exe", type=Path)
    executable = str(parser.parse_args().codex_exe.resolve(strict=True))
    if not __debug__:
        parser.error("Run without -O")
    original = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="ab-review-") as temp, ResponsesServer() as server:
        try:
            server.RequestHandlerClass = RequestApproval
            server.resume.set()
            bridge = isolate(Path(temp), executable, server.server_port)
            if os.name == "nt":
                with (Path(temp)/".codex"/"config.toml").open("a", encoding="utf-8") as stream:
                    stream.write('\n[windows]\nsandbox = "unelevated"\n')
            try:
                check(bridge)
            finally:
                bridge._restart_state["restarting"] = True
                time.sleep(1)
        finally:
            os.chdir(original)
