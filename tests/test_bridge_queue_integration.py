import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from bridge.turn_queue import TurnQueueManager
from bridge.codex_native_queue import QueueRPCError


class BridgeQueueIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="bridge-queue-test-")
        cls.addClassCleanup(cls.directory.cleanup)
        root = Path(cls.directory.name)
        source = Path(__file__).resolve().parents[1] / "agy_bridge.py"
        copied = root / "agy_bridge.py"
        shutil.copyfile(source, copied)
        spec = importlib.util.spec_from_file_location("bridge_queue_under_test", copied)
        cls.bridge = importlib.util.module_from_spec(spec)
        popen = subprocess.Popen.__init__
        try:
            spec.loader.exec_module(cls.bridge)
        finally:
            subprocess.Popen.__init__ = popen

    def test_sse_and_refresh_share_same_queue_snapshot(self):
        bridge = self.bridge
        with tempfile.TemporaryDirectory() as root:
            manager = TurnQueueManager(str(Path(root) / "turn_queues.json"))
            local, _ = manager.enqueue("codex", "thread", text="local")
            native = {"id": "cxq_test", "source": "codex-native"}
            with (patch.object(bridge, "_turn_q", return_value=manager),
                  patch.object(bridge, "_codex_native_queue_items", return_value=[native]),
                  patch.object(bridge, "_codex_stream_emit") as emit):
                items = bridge._emit_queue_state("codex", "thread")
                self.assertEqual([item["id"] for item in items], [native["id"], local["id"]])
                self.assertEqual(emit.call_args.args[1]["queuedMessages"], items)
                self.assertEqual(bridge._queue_state_dict("codex", "thread")["queuedMessages"], items)

    def test_rejected_native_add_persists_a_single_editable_bridge_message(self):
        bridge = self.bridge
        with tempfile.TemporaryDirectory() as root:
            manager = TurnQueueManager(str(Path(root) / "turn_queues.json"))
            with (patch.object(bridge, "_turn_q", return_value=manager),
                  patch.object(bridge, "_codex_submissions", return_value=[]),
                  patch.object(bridge, "_draft_get", return_value=None),
                  patch.object(bridge, "_codex_prefs_get", return_value={"cwd": root}),
                  patch.object(bridge, "_turn_clear_interrupted"),
                  patch.object(bridge, "_codex_native_queue_items", return_value=[]),
                  patch.object(bridge, "_codex_writer_lock_held", return_value=False),
                  patch.object(bridge, "resolve_codex_exe", return_value="fake"),
                  patch("bridge.codex_native_queue.queue_operation",
                        side_effect=QueueRPCError("rejected", "QUEUE_RPC_REJECTED", "reject")),
                  patch.object(bridge, "_ensure_external_queue_watcher"),
                  patch.object(bridge, "_codex_stream_emit"),
                  patch.object(bridge, "diag_log"),
                  patch.object(bridge, "_codex_start_app_server_turn", side_effect=bridge._CodexDesktopLocked) as start):
                first = bridge.codex_send("thread", "message", mid="same")
                second = bridge.codex_send("thread", "message", mid="same")
                self.assertEqual(first["queueItem"]["id"], second["queueItem"]["id"])
                self.assertEqual(start.call_count, 1)
                self.assertEqual(len(TurnQueueManager(str(Path(root) / "turn_queues.json")).list_items("codex", "thread")), 1)

    def desktop(self, *, locked=True):
        bridge = self.bridge
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manager = TurnQueueManager(str(root / "local.json"))
        db = sqlite3.connect(root / "queue.sqlite")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE queued_items (id,thread_id,payload_json,queue_order,created_at_ms,updated_at_ms)")
        self.enterContext(patch.multiple(
            bridge, CODEX_SUBMISSIONS_PATH=str(root / "receipts.json"), CODEX_QUEUE_DB=str(root / "queue.sqlite"),
            _turn_q=lambda: manager, _draft_get=lambda *_: None, _codex_prefs_get=lambda *_: {"cwd": str(root)},
            _codex_writer_lock_held=lambda _: locked, resolve_codex_exe=lambda: "fake",
            _turn_clear_interrupted=lambda *_: None, _codex_stream_emit=lambda *_: None,
            diag_log=lambda *_a, **_k: None, _ensure_codex_native_watcher=lambda _: None,
        ))
        start = self.enterContext(patch.object(bridge, "_codex_start_app_server_turn",
                                              side_effect=bridge._CodexDesktopLocked))
        def add(exe, tid, action, *, client_id, inputs):
            self.assertEqual(action, "add")
            self.assertTrue(bridge._codex_submissions(tid)[0]["deliveryUnknown"])
            payload = {"UserInput": {"content": inputs, "client_id": client_id}}
            db.execute("INSERT INTO queued_items VALUES (?,?,?,0,10,10)", ("q1", tid, json.dumps(payload)))
            db.commit()
            return {"queuedSubmission": {"id": "q1", "input": inputs, "clientUserMessageId": client_id}}
        rpc = self.enterContext(patch("bridge.codex_native_queue.queue_operation", side_effect=add))
        return manager, start, rpc

    def test_locked_writer_receives_once_even_after_receipts_reloaded(self):
        manager, start, rpc = self.desktop()
        bridge = self.bridge
        first = bridge.codex_send("thread", "message", mid="same")
        second = bridge.codex_send("thread", "message", mid="same")
        self.assertEqual(first["transport"], "codex-queue")
        self.assertEqual(first["submission"], second["submission"])
        self.assertFalse(first["queueItem"]["canStart"])
        self.assertEqual(first["queueItem"]["mid"], "same")
        self.assertEqual(first["submission"]["queueItemId"], "cxq_q1")
        self.assertEqual(manager.list_items("codex", "thread"), [])
        rpc.assert_called_once()
        start.assert_not_called()

    def test_lock_race_dispatches_existing_message_without_stealing_writer(self):
        manager, start, rpc = self.desktop(locked=False)
        bridge = self.bridge
        manager.enqueue("codex", "thread", text="pending", mid="old")
        item, _ = manager.pop_next("codex", "thread")
        result = bridge._dispatch_queued_item("codex", "thread", item, steer=True)
        self.assertTrue(result["queued"])
        self.assertEqual(result["submission"]["mid"], "old")
        start.assert_called_once()
        rpc.assert_called_once()
        with patch.object(bridge, "_emit_queue_state") as event:
            self.assertFalse(bridge._notify_queue_dispatch("codex", "thread", item, result))
            event.assert_called_once_with("codex", "thread", "queue_updated")

    def test_lost_ack_reconciles_native_id_without_replay(self):
        _, _, rpc = self.desktop()
        add = rpc.side_effect
        def lose_reply(*args, **kwargs):
            add(*args, **kwargs)
            raise QueueRPCError("unknown", "QUEUE_OUTCOME_UNKNOWN", "EOF")
        rpc.side_effect = lose_reply
        result = self.bridge.codex_send("thread", "message", mid="same")
        self.assertFalse(result["deliveryUnknown"])
        self.assertEqual(result["submission"]["queueItemId"], "cxq_q1")
        self.bridge.codex_send("thread", "message", mid="same")
        rpc.assert_called_once()

    def test_unknown_add_blocks_retry_and_matches_exact_history_client_id(self):
        manager, _, rpc = self.desktop()
        bridge = self.bridge
        rpc.side_effect = QueueRPCError("unknown", "QUEUE_OUTCOME_UNKNOWN", "EOF")
        for _ in range(2):
            result = bridge.codex_send("thread", "message", mid="same")
            self.assertTrue(result["deliveryUnknown"])
            self.assertFalse(result["queued"])
        rpc.assert_called_once()
        self.assertFalse(manager.list_items("codex", "thread"))
        self.assertEqual(bridge._codex_unconfirmed_submissions("thread", []), [result["submission"]])
        history = [{"role": "user", "codexClientId": rpc.call_args.kwargs["client_id"], "text": "edited"}]
        self.assertFalse(bridge._codex_unconfirmed_submissions("thread", history))
        self.assertEqual(history[0]["submissionMid"], "same")
        self.assertFalse(bridge._codex_submissions("thread")[0]["deliveryUnknown"])

    def test_late_ack_cancel_does_not_leave_a_ghost_message(self):
        _, _, rpc = self.desktop()
        bridge = self.bridge
        rpc.side_effect = QueueRPCError("unknown", "QUEUE_OUTCOME_UNKNOWN", "EOF")
        bridge.codex_send("thread", "message", mid="lost")
        key = rpc.call_args.kwargs["client_id"]
        bridge._codex_change_queue_receipt("thread", "cxq_late", client_id=key, removed=True)
        self.assertFalse(bridge._codex_unconfirmed_submissions("thread", []))
        with self.assertRaises(ValueError):
            bridge.codex_send("thread", "message", mid="lost")
        rpc.assert_called_once()

    def test_manual_resume_continues_remaining_local_queue(self):
        manager, _, rpc = self.desktop()
        bridge = self.bridge
        for mid in ("first", "second"):
            manager.enqueue("codex", "thread", text=mid, mid=mid)
        first, _ = manager.pop_next("codex", "thread")
        with patch.object(bridge, "_ensure_external_queue_watcher") as watch:
            bridge._dispatch_queued_item("codex", "thread", first)
            watch.assert_called_once_with("codex", "thread")
        rpc.assert_called_once()

    def test_restart_skips_paused_interrupted_and_unrelated_sessions(self):
        manager, _, _ = self.desktop()
        for tid in ("pending", "paused", "interrupted"):
            manager.enqueue("codex", tid, text=tid)
        manager.set_paused("codex", "paused", True)
        manager.enqueue("agy", "other", text="other")
        with (patch.object(self.bridge, "_turn_interrupted_info", side_effect=lambda ag, tid: tid == "interrupted"),
              patch.object(self.bridge, "_ensure_external_queue_watcher") as watch):
            self.bridge._resume_codex_queues()
            watch.assert_called_once_with("codex", "pending")

    def test_unsupported_add_backs_off_and_pauses_without_losing_message(self):
        manager, start, rpc = self.desktop()
        bridge = self.bridge
        manager.enqueue("codex", "thread", text="original", mid="pending")
        rpc.side_effect = QueueRPCError("unavailable", "QUEUE_RPC_UNSUPPORTED", "unsupported")
        with (patch.object(bridge.threading, "Thread") as worker,
              patch.object(bridge, "time", wraps=time) as watcher_clock):
            # Only skip watcher backoff. Windows persistence retries need real delays.
            sleep = watcher_clock.sleep
            sleep.side_effect = lambda _: None
            bridge._ensure_external_queue_watcher("codex", "thread")
            worker.call_args.kwargs["target"]()
            self.assertEqual([c.args[0] for c in sleep.call_args_list if c.args[0] > 1], [5, 10])
        start.assert_not_called()
        self.assertEqual(rpc.call_count, 3)
        self.assertTrue(manager.is_paused("codex", "thread"))
        self.assertEqual([q["mid"] for q in manager.list_items("codex", "thread")], ["pending"])
        self.assertFalse(bridge._codex_submissions("thread"))

    def test_generic_access_denied_is_not_a_writer_conflict(self):
        self.desktop(locked=False)
        self.assertFalse(self.bridge._codex_writer_conflict("Access is denied", "thread"))
        self.assertTrue(self.bridge._codex_writer_conflict("Thread already has an active writer", "thread"))

    def test_native_only_recovery_never_reports_empty(self):
        bridge = self.bridge
        with tempfile.TemporaryDirectory() as root:
            manager = TurnQueueManager(str(Path(root) / "turn_queues.json"))
            with (patch.object(bridge, "_turn_q", return_value=manager),
                  patch.object(bridge, "_codex_native_queue_items", return_value=[{"id": "cxq_test"}]),
                  patch.object(bridge, "_codex_native_queue_action", return_value={"dispatched": True}) as action,
                  patch.object(bridge, "_turn_clear_interrupted"),
                  patch.object(bridge, "_codex_stream_emit")):
                result = bridge.session_recover("codex", "thread", "resume_queue")
                self.assertTrue(result["dispatched"])
                self.assertNotIn("empty", result)
                action.assert_called_once_with("thread", "steer", {"itemId": "cxq_test"})


if __name__ == "__main__":
    unittest.main()
