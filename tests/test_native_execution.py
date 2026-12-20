"""Native execution guards with synthetic ACP and Codex RPC peers only."""
import importlib.util
import io
import json
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import wb_api
from bridge.interactions import PendingInteractionManager, agy_review_details
from bridge.send_receipts import SendReceipts
from bridge.turn_queue import TurnQueueManager


class NativeExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        copied = Path(tmp.name) / "agy_bridge.py"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "agy_bridge.py", copied)
        spec = importlib.util.spec_from_file_location("native_bridge_under_test", copied)
        cls.bridge = importlib.util.module_from_spec(spec)
        popen = subprocess.Popen.__init__
        try:
            spec.loader.exec_module(cls.bridge)
        finally:
            subprocess.Popen.__init__ = popen

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.q = TurnQueueManager(str(self.folder / "queue.json"))
        self.ix = PendingInteractionManager(str(self.folder / "pending.json"))
        b = self.bridge
        self.bus = Mock()
        self.enterContext(patch.multiple(
            b, DATA_DIR=str(self.folder), _turn_q=lambda: self.q, _ix_mgr=lambda: self.ix,
            _codex_stream_emit=Mock(), _agy_stream_emit=Mock(), _emit_bus_event=self.bus,
            _codex_desktop_run_state=lambda _: False, _codex_writer_lock_held=lambda _: False,
            _codex_native_queue_items=lambda _: [], _codex_prefs_get=lambda _: {},
            _agy_transcript_tail_running=lambda _: False, _codex_active_turns={}, _agy_active_turns={},
            _codex_close_proc=Mock(), _wal=Mock(read=Mock(return_value={})),
            _turn_mark_done=Mock(), _turn_mark_interrupted=Mock(), diag_log=Mock(),
            _turn_clear_interrupted=Mock(), _codex_submissions=lambda _: [],
            _draft_get=lambda *_: None, _draft_resolve_id=lambda sid: sid))
        self.proc = Mock(stdin=io.StringIO())
        self.proc.poll.return_value = None
        self.state = {"turn_id": "one", "proc": self.proc, "stdin_lock": threading.Lock(),
                      "next_id": 10, "msg_q": queue.Queue(), "stderr_lines": []}

    def test_missing_workspace_never_falls_back_to_home(self):
        b = self.bridge
        missing = str(self.folder / "removed")
        with (patch.object(b, "resolve_agy_cli", return_value="agy"),
              patch.object(b, "resolve_codex_exe", return_value="codex"),
              patch.object(b, "_draft_get", return_value={"cwd": missing}),
              patch.object(b, "_draft_delete") as discard,
              patch.object(b, "_agy_acp_open_session") as agy_open,
              patch.object(b, "_codex_start_app_server_turn") as codex_open):
            for create in (b.agy_create_session, b.codex_create_session):
                with self.assertRaisesRegex(ValueError, "指定的工作区目录不存在"):
                    create(missing)
            for send in (b.agy_send, b.codex_send):
                with self.assertRaisesRegex(ValueError, "指定的工作区目录不存在"):
                    send("draft", "test")
            discard.assert_not_called()
            agy_open.assert_not_called()
            codex_open.assert_not_called()
            self.assertEqual(b._normalize_input_cwd(""), b.HOME)

    def test_exact_permission_kind_and_payload(self):
        self.assertNotIn("--dangerously-skip-permissions", self.bridge._agy_acp_cmd("agy", "d"))
        tool = {"title": "run", "rawInput": {"cmd": "test"}}
        allow = {"kind": "allow_once", "optionId": "yes"}
        always = {"kind": "allow_always", "optionId": "always"}
        reject = {"kind": "reject_once", "optionId": "no"}
        for opts in ([allow, always, reject], [always, reject, allow]):
            review, actions = agy_review_details({"toolCall": tool, "options": opts})
            self.assertTrue(review["canApprove"])
            self.assertEqual(actions, {"allow_once": "yes", "reject": "no"})
        for opts in ([always], [allow, allow], [allow, dict(always, optionId="yes")], [{"optionId": "allow_once"}]):
            self.assertFalse(agy_review_details({"toolCall": tool, "options": opts})[0]["canApprove"])
        self.assertFalse(agy_review_details({"options": [allow]})[0]["canApprove"])

    def test_permission_pending_until_decision(self):
        b = self.bridge
        b._agy_active_turns["thread"] = self.state
        msg = {"method": "session/request_permission", "id": 18, "params": {
            "sessionId": "thread", "toolCall": {"title": "run", "rawInput": {"command": "private"}},
            "options": [{"kind": "allow_always", "optionId": "persistent"},
                        {"kind": "allow_once", "optionId": "single"}]}}
        th = threading.Thread(target=b._agy_wait_approval,
                              args=(self.proc, self.state["stdin_lock"], "thread", self.state, msg),
                              daemon=True)
        th.start()
        for _ in range(100):
            if self.ix.list_pending():
                break
            time.sleep(.01)
        self.assertEqual(self.proc.stdin.getvalue(), "")
        rec = self.ix.list_pending(include_review=True)[0]
        self.ix.respond(rec["interactionId"], action="allow_once", expected={**rec, "confirmed": True})
        th.join(2)
        self.assertEqual(json.loads(self.proc.stdin.getvalue())["result"]["outcome"],
                         {"outcome": "selected", "optionId": "single"})
        self.assertNotIn("private", str(self.bus.call_args_list))

    def test_unbound_permission_cancels(self):
        self.bridge._agy_acp_handle_server_request(self.proc, self.state["stdin_lock"], {
            "id": 17, "method": "session/request_permission",
            "params": {"options": [{"optionId": "grant", "kind": "allow_once"}]}})
        self.assertEqual(json.loads(self.proc.stdin.getvalue())["result"]["outcome"], {"outcome": "cancelled"})

    def test_delayed_approval_cannot_target_next_prompt(self):
        b = self.bridge
        b._agy_active_turns["thread"] = self.state
        msg = {"method": "session/request_permission", "id": 42, "params": {"sessionId": "thread"}}
        b._agy_wait_approval(self.proc, self.state["stdin_lock"], "thread", self.state, msg, "older-turn")
        self.assertEqual(json.loads(self.proc.stdin.getvalue())["result"]["outcome"], {"outcome": "cancelled"})
        self.assertFalse(self.ix.list_pending())

    def test_acp_reader_confirms_only_terminal_result(self):
        b = self.bridge
        b._agy_active_turns["thread"] = self.state
        self.state.update(cancel_sent=True, stop_event=threading.Event(), app_data_dir="test")
        self.state["msg_q"].put(json.dumps({"id": 1, "result": {"stopReason": "cancelled"}}))
        accepted = threading.Event()
        with patch.object(b, "_agy_acp_close_proc"), patch.object(b, "audit"):
            b._agy_drive_acp_turn("thread", self.state, 1, threading.Event(), {}, accepted)
        self.assertTrue(self.state.get("stop_confirmed"))
        self.assertTrue(self.state["stop_event"].is_set())

    def test_stop_and_send_requires_actual_terminal_ack(self):
        b = self.bridge
        b._agy_active_turns["thread"] = self.state
        def fake_stop(cid, expected, stop_event):
            stop_event.set()
            return {"ok": True}
        with patch.object(b, "agy_stop", side_effect=fake_stop):
            with self.assertRaises(ValueError):
                b._agy_stop_before_send("thread", None)
            self.state["stop_confirmed"] = True
            b._agy_stop_before_send("thread", None)

    def test_active_and_desktop_capabilities(self):
        b = self.bridge
        b._agy_active_turns["ag"] = self.state
        b._codex_active_turns["cx"] = self.state
        ag = b._session_execution("agy", "ag")
        cx = b._session_execution("codex", "cx")
        self.assertTrue(ag["canStopAndSend"] and not ag["canSteer"])
        self.assertTrue(cx["canSteer"] and not cx["canStopAndSend"])
        self.state["turn_id"] = "next"
        with self.assertRaises(ValueError):
            b.codex_stop("cx", expected=cx["revision"])
        with self.assertRaises(ValueError):
            b.agy_stop("ag", expected=ag["revision"])
        self.assertFalse(self.proc.stdin.getvalue())
        with patch.object(b, "_codex_prefs_get", return_value={"reviewPolicy": "workspace"}):
            desktop = b._session_execution("codex", "other", external_running=True)
            self.assertEqual(desktop["owner"], "desktop")
            self.assertFalse(desktop["canStop"] or desktop["canSend"] or desktop["canSteer"])
        self.assertFalse(b._session_execution("agy", "other", external_running=True)["canStop"])
        self.assertFalse(b._session_execution("workbuddy", "other", wb_state=(None, ""))["canSend"])

    def test_rejected_steer_does_not_interrupt(self):
        b = self.bridge
        b._codex_active_turns["thread"] = self.state
        key = ("codex", "thread")
        self.q.enqueue(*key, text="first")
        entry, _ = self.q.enqueue(*key, text="second", attachments=["pic"], contexts=[{"id": "ref"}])
        item, _ = self.q.claim(*key, entry["id"], force=True, show_pending=True)
        waiting = self.q.snapshot(*key)[0]
        self.assertTrue(waiting[1]["dispatching"])
        self.assertFalse(waiting[1]["canEdit"])
        ticket = b._codex_request_steer("thread", self.state, [{"type": "text", "text": "second"}],
                                         item["_claim"], None, "m")
        self.state["msg_q"].put(json.dumps({"id": 11, "error": {"message": "rejected"}}))
        self.state["msg_q"].put(None)
        b._codex_drive_turn("thread", self.state)
        self.assertTrue(ticket["event"].is_set())
        self.assertEqual(ticket["result"], "rejected")
        self.assertEqual([json.loads(x)["method"] for x in self.proc.stdin.getvalue().splitlines()], ["turn/steer"])
        self.assertTrue(self.q.is_paused(*key))
        self.assertEqual(self.q.list_items(*key)[1], entry)

    def test_late_ack_reconciles_only_matching_claim(self):
        key = ("codex", "thread")
        item, _ = self.q.enqueue(*key, text="kept")
        claimed, _ = self.q.claim(*key, item["id"], force=True, show_pending=True)
        self.q.settle(*key, claimed, "unknown")
        self.assertTrue(self.q.snapshot(*key)[0][0]["deliveryUnknown"])
        self.assertFalse(self.q.settle(*key, {"_claim": "other"}, "accepted", confirmed=True))
        self.assertTrue(self.q.settle(*key, claimed, "accepted", confirmed=True))
        self.assertFalse(self.q.snapshot(*key)[0])

    def test_ordinary_agy_send_obeys_paused_and_unknown_queue(self):
        b = self.bridge
        key = ("agy", "thread")
        self.q.enqueue(*key, text="first", mid="a")
        self.q.set_paused(*key, True)
        with (patch.object(b, "resolve_agy_cli", return_value="agy"),
              patch.object(b, "_agy_acp_open_session") as launch,
              patch.object(b, "_ensure_external_queue_watcher") as watcher):
            self.assertTrue(b.agy_send("thread", "second", mid="b")["queued"])
            claimed, _ = self.q.claim(*key, force=True)
            self.q.settle(*key, claimed, "unknown")
            result = b.agy_send("thread", "third", mid="c")
            self.assertTrue(result["queuePaused"])
            self.assertEqual([x["mid"] for x in result["queuedMessages"]], ["a", "b", "c"])
            watcher.assert_not_called()
            launch.assert_not_called()

    def test_edit_owner_token_and_late_cancel(self):
        key = ("codex", "thread")
        item, _ = self.q.enqueue(*key, text="first")
        iid = item["id"]
        self.assertTrue(self.q.set_editing(*key, iid, token="private_token"))
        self.assertNotIn("private_token", (self.folder / "queue.json").read_text())
        self.assertNotIn("private_token", str(self.q.snapshot(*key)))
        for other in ("b", None):
            with self.assertRaises(ValueError):
                self.q.set_editing(*key, iid, token=other)
            self.assertFalse(self.q.set_editing(*key, iid, False, token=other))
            with self.assertRaises(ValueError):
                self.q.update_item(*key, iid, token=other, text="bad")
        with self.assertRaises(ValueError):
            self.q.extract(*key, iid)
        with self.assertRaises(ValueError):
            self.q.clear(*key)
        self.assertIsNone(self.q.claim(*key)[0])
        self.assertTrue(self.q.set_editing(*key, iid, False, token="private_token"))
        self.assertTrue(self.q.set_editing(*key, iid, token="b"))
        self.assertFalse(self.q.set_editing(*key, iid, False, token="private_token"))
        saved, _ = self.q.update_item(*key, iid, token="b", text="saved")
        self.assertEqual(saved["text"], "saved")
        with self.assertRaises(ValueError):
            self.q.update_item(*key, iid, token="b", text="stale")
        self.assertEqual(self.q.claim(*key)[0]["text"], "saved")

    def test_abandoned_editor_pauses_on_restart_or_expiry(self):
        key = ("agy", "thread")
        item, _ = self.q.enqueue(*key, text="first")
        self.q.set_editing(*key, item["id"], token="a")
        restarted = TurnQueueManager(str(self.folder / "queue.json"))
        self.assertTrue(restarted.is_paused(*key))
        self.assertIsNone(restarted.claim(*key)[0])
        future = time.monotonic() + 1801
        with patch("bridge.turn_queue.time.monotonic", return_value=future):
            self.assertIsNone(self.q.claim(*key)[0])
            self.assertTrue(self.q.is_paused(*key))
            self.assertFalse(self.q.is_item_editing(*key, item["id"]))
            self.q.set_paused(*key, False)
            self.assertEqual(self.q.claim(*key)[0]["id"], item["id"])

    def test_workbuddy_exact_request_id(self):
        info = {"id": "wb", "state": "running", "updatedAt": int(time.time()*1000)}
        req = {"id": "new", "state": "running"}
        self.assertEqual(wb_api.execution("wb", {"info": info, "history": {"requests": [req]}}), (True, "new"))
        with (patch.object(wb_api, "require_ready"), patch.object(wb_api, "execution", return_value=(True, "new")),
              patch.object(wb_api, "client") as client):
            self.assertFalse(wb_api.stop("wb", expected="old")["ok"])
            client.assert_not_called()

    def test_late_native_confirmation_never_replays(self):
        b = self.bridge
        book = SendReceipts(self.folder)
        data = {"id": "t", "mid": "m", "content": "test"}
        book.execute("codex", data, lambda: {"deliveryUnknown": True}, self.fail)
        row = {"mid": "m", "clientId": "client", "queueItemId": "cxq_n", "deliveryUnknown": False}
        with (patch.object(b, "_codex_submissions", return_value=[row]),
              patch.object(b, "_codex_public_submission", return_value={})):
            self.assertEqual(b._send_status("codex", "t", "m")["status"], "accepted")
        book.confirm("codex", "t", "m", "rejected")
        self.assertTrue(book.execute("codex", data, self.fail, self.fail)["ok"])
