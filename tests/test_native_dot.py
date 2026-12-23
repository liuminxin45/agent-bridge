"""Simulate Core and exercise the same Bridge HTTP handlers used by Edge."""
import http.client
import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import agy_bridge as bridge
from bridge import phd_dot as dot


class NativeDotTest(unittest.TestCase):
    def setUp(self):
        self.profile = "sample"
        self.sid = dot.key(self.profile)
        self.running = None
        self.chat = []
        self.stops = []
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.adapter = dot.Dot()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in [patch.object(dot, "call", self.call), patch.object(dot, "request", self.stream),
                  patch.multiple(bridge, _phd=self.adapter, DATA_DIR=tmp.name)]:
            p.start()
            self.addCleanup(p.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.cancelled.set)

    def call(self, method, path, body=None):
        if path == "profile/me":
            return dict(profileId=self.profile)
        if path.startswith("workspace/dot-timeline?"):
            return dict(ok=True, totalCount=1, items=[dict(role="user", requestId=self.running, content="sample")])
        if path == "workspace/queue":
            self.assertEqual(body["action"], "turn-status")
            return dict(status="running")
        self.assertEqual((method, path, body["action"]), ("PATCH", "workspace/conversations", "cancel-turn"))
        self.stops.append(body)
        self.cancelled.set()
        return dict(cancelled=True, stopping=True)

    @contextmanager
    def stream(self, method, path, body):
        self.assertEqual((method, path), ("POST", "workspace/chat-stream"))
        self.chat.append(body)

        def events():
            yield b'{"type":"approval-request"}'
            self.cancelled.wait(5)
            yield b'{"type":"error","cancelled":true}'
        try:
            yield events()
        finally:
            self.finished.set()

    def api(self, action, data=None, origin=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = origin
        try:
            conn.request("POST" if data else "GET", "/api/codex/" + action,
                         json.dumps(data) if data else None, headers)
            return json.loads(conn.getresponse().read())
        finally:
            conn.close()

    def test_native_destination_and_first_window(self):
        with patch.object(dot, "timeline") as timeline:
            self.assertEqual(self.api("dot-main")["id"], self.sid)
            timeline.assert_not_called()
            timeline.return_value = dict(totalCount=745, items=[
                dict(role="assistant", content=str(i)) for i in range(733, 745)])
            page = self.api("transcript/" + self.sid + "?limit=12")
            timeline.assert_called_once_with("sample", 12)
            self.assertTrue(page["hasBefore"])
            self.assertEqual([m["idx"] for m in page["messages"]], list(range(733, 745)))
            timeline.reset_mock()
            delta = self.api("transcript/" + self.sid + "?limit=12&after_idx=742")
            timeline.assert_called_once_with("sample", 12)
            self.assertEqual([m["idx"] for m in delta["messages"]], [743, 744])

    def test_owned_turn_and_receipt(self):
        data = dict(id=self.sid, content="hello", mid="sample", profileId="wrong", model="wrong",
                    conversationId="wrong", writePermissionMode="full")
        self.assertTrue(self.api("send", data)["ok"])
        self.assertTrue(self.api("send", data)["replayed"])
        self.assertEqual(len(self.chat), 1)
        sent = self.chat[0]
        self.assertEqual(sent, dict(dot.target("sample", sent["requestId"]), question="hello",
                                    mode="ask", items=[], imagePaths=[]))
        state = self.api("transcript/" + self.sid)
        self.assertIn("PHD", state["dotNotice"])
        self.assertTrue(state["execution"]["canStop"])
        self.assertFalse(state["execution"]["canSend"])
        self.assertIn(dict(agent="codex", id=self.sid), bridge._active_bridge_turns())
        self.assertTrue(self.api("stop", dict(id=self.sid, expectedExecution=state["execution"]["revision"]))["ok"])
        self.assertTrue(self.finished.wait(2))
        self.assertEqual(self.stops, [dict(dot.target("sample", sent["requestId"]), action="cancel-turn")])

    def test_stop_requires_current_request_and_account(self):
        self.running = "old"
        state = self.api("transcript/" + self.sid)
        stop = dict(id=self.sid, expectedExecution=state["execution"]["revision"])
        self.running = "new"
        self.assertFalse(self.api("stop", stop)["ok"])
        self.running = "old"
        self.profile = "different"
        self.assertFalse(self.api("stop", stop)["ok"])
        self.assertFalse(self.stops)
        self.profile = "sample"
        self.assertTrue(self.api("stop", stop)["ok"])
        self.assertEqual(self.stops[0]["requestId"], "old")

    def test_no_unsafe_dispatch(self):
        data = dict(id=self.sid, content="hello", mid="sample")
        self.assertFalse(self.api("send", data, "https://untrusted.example")["ok"])
        self.assertFalse(self.api("send", dict(data, attachments=["file"]))["ok"])
        self.running = "busy"
        self.assertFalse(self.api("send", dict(data, mid="different"))["ok"])
        self.assertFalse(self.chat)
        self.assertFalse(dot.trusted_connection("192.168.0.2", "192.168.0.3"))
        self.assertTrue(dot.trusted_connection("100.70.0.2", "100.70.0.3"))
