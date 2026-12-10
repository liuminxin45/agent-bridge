import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bridge.turn_queue import TurnQueueManager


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

    def test_desktop_lock_persists_a_single_editable_bridge_message(self):
        bridge = self.bridge
        with tempfile.TemporaryDirectory() as root:
            manager = TurnQueueManager(str(Path(root) / "turn_queues.json"))
            with (patch.object(bridge, "_turn_q", return_value=manager),
                  patch.object(bridge, "_codex_submissions", return_value=[]),
                  patch.object(bridge, "_draft_get", return_value=None),
                  patch.object(bridge, "_codex_prefs_get", return_value={"cwd": root}),
                  patch.object(bridge, "_turn_clear_interrupted"),
                  patch.object(bridge, "_codex_native_queue_items", return_value=[]),
                  patch.object(bridge, "_ensure_external_queue_watcher"),
                  patch.object(bridge, "_codex_stream_emit"),
                  patch.object(bridge, "diag_log"),
                  patch.object(bridge, "_codex_start_app_server_turn", side_effect=bridge._CodexDesktopLocked) as start):
                first = bridge.codex_send("thread", "message", mid="same")
                second = bridge.codex_send("thread", "message", mid="same")
                self.assertEqual(first["queueItem"]["id"], second["queueItem"]["id"])
                self.assertEqual(start.call_count, 1)
                self.assertEqual(len(TurnQueueManager(str(Path(root) / "turn_queues.json")).list_items("codex", "thread")), 1)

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
