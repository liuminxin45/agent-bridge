"""Durable submission and optimistic queue concurrency regressions."""

from concurrent.futures import ThreadPoolExecutor
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge.send_receipts import SendReceipts
from bridge.turn_queue import QueueVersionError, TurnQueueManager


class SendReceiptsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = temp.name
        self.data = {"id": "thread", "mid": "one", "content": "private message", "attachments": ["private file"]}
        self.send = Mock(return_value={"ok": True, "id": "real", "queued": True, "queuedMessages": [self.data]})

    def execute(self, agent="codex", **overrides):
        return SendReceipts(self.directory).execute(
            agent, {**self.data, **overrides}, self.send, lambda e: {"ok": False, "error": str(e)})

    def test_restart_replay_concurrent_and_redacted(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            replies = list(pool.map(lambda _: self.execute(), range(100)))
        self.send.assert_called_once()
        self.assertEqual(sum(not r.get("replayed") for r in replies), 1)
        self.assertTrue(all(r["receiptState"] in {"accepted", "pending"} for r in replies))
        recovered = self.execute()
        self.assertTrue(recovered["replayed"])
        self.assertTrue(recovered["queued"])
        self.assertEqual(recovered["id"], "real")
        self.assertNotIn("queuedMessages", recovered)
        self.assertNotIn(b"private", Path(SendReceipts(self.directory).path).read_bytes())

    def test_reserved_before_dispatch(self):
        entered, release = threading.Event(), threading.Event()

        def send():
            entered.set()
            self.assertTrue(release.wait(5))
            return {"ok": True}

        self.send.side_effect = send
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.execute)
            self.assertTrue(entered.wait(5))
            try:
                self.assertEqual(self.execute()["receiptState"], "pending")
            finally:
                release.set()
            self.assertTrue(first.result()["ok"])
        self.send.assert_called_once()

    def test_scoped_by_agent_and_conversation_and_detects_payload_collision(self):
        self.execute()
        self.assertEqual(self.execute(content="changed")["code"], "MESSAGE_CONFLICT")
        self.execute(agent="workbuddy")
        self.execute(id="another")
        self.assertEqual(self.send.call_count, 3)
        receipts = SendReceipts(self.directory)
        self.assertEqual(receipts.lookup("agy", "thread", "one")["status"], "missing")
        self.assertEqual(receipts.lookup("codex", "thread", "one")["status"], "accepted")

    def test_uncertain_transport_never_retries(self):
        self.send.side_effect = TimeoutError("transport disconnected")
        self.assertEqual(self.execute()["receiptState"], "unknown")
        self.assertEqual(self.execute()["receiptState"], "unknown")
        self.send.assert_called_once()

    def test_legacy_and_rejection(self):
        self.send.side_effect = ValueError("no content")
        self.assertEqual(self.execute()["receiptState"], "rejected")
        self.send.side_effect = None
        self.assertTrue(self.execute(mid="")["ok"])

    def test_concurrent_queue_edit_conflict_does_not_dispatch_or_delete(self):
        queue = TurnQueueManager()
        with patch("bridge.turn_queue.time.time", return_value=100):
            original, _ = queue.enqueue("codex", "thread", text="before")
            k = ("codex", "thread", original["id"])
            v = original["updatedAt"]
            current, _ = queue.update_item(*k, expected=v, text="current")
            self.assertGreater(current["updatedAt"], v)
        for method in (queue.extract, queue.set_editing, queue.update_item):
            with self.assertRaises(QueueVersionError):
                method(*k, expected=v)
        self.assertEqual(queue.list_items(*k[:2])[0]["text"], "current")


if __name__ == "__main__":
    unittest.main()
