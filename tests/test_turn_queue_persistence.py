import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bridge.turn_queue import TurnQueueManager


class TurnQueuePersistenceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = str(Path(directory.name) / "turn_queues.json")
        self.queue = TurnQueueManager(self.path)

    def test_failed_enqueue_does_not_acknowledge_a_nondurable_message(self):
        with patch("bridge.turn_queue.atomic_json_save", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.queue.enqueue("codex", "thread", mid="request", text="message")
        self.assertEqual(self.queue.list_items("codex", "thread"), [])

        item, _ = self.queue.enqueue("codex", "thread", mid="request", text="message")
        after_restart = TurnQueueManager(self.path)
        self.assertEqual(after_restart.list_items("codex", "thread"), [item])

    def test_failed_edit_and_dequeue_preserve_original_item_and_lock(self):
        item, _ = self.queue.enqueue("codex", "thread", text="original")
        self.queue.set_editing("codex", "thread", item["id"])
        with patch("bridge.turn_queue.atomic_json_save", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.queue.update_item("codex", "thread", item["id"], text="changed")
            with self.assertRaises(PermissionError):
                self.queue.pop_next("codex", "thread")

        self.assertTrue(self.queue.is_item_editing("codex", "thread", item["id"]))
        self.assertIsNone(self.queue.pop_next_if_unpaused("codex", "thread")[0])
        after_restart = TurnQueueManager(self.path)
        self.assertEqual(after_restart.list_items("codex", "thread"), [item])

    def test_failed_transfer_preserves_both_sessions(self):
        old, _ = self.queue.enqueue("codex", "draft", text="pre-launch")
        new, _ = self.queue.enqueue("codex", "thread", text="existing")
        self.queue.set_paused("codex", "draft", True)
        self.queue.set_editing("codex", "draft", old["id"])
        with patch("bridge.turn_queue.atomic_json_save", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.queue.transfer_session("codex", "draft", "thread")

        self.assertTrue(self.queue.is_paused("codex", "draft"))
        self.assertTrue(self.queue.is_item_editing("codex", "draft", old["id"]))
        self.assertEqual(self.queue.list_items("codex", "thread"), [new])
        after_restart = TurnQueueManager(self.path)
        self.assertEqual(after_restart.list_items("codex", "draft"), [old])
        self.assertEqual(after_restart.list_items("codex", "thread"), [new])
