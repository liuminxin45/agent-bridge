import json
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from bridge import codex_native_queue


class NativeQueueTests(unittest.TestCase):
    def setUp(self):
        self.original = [{"type": "text", "text": "old draft", "text_elements": []}]
        self.replacement = [{"type": "text", "text": "new draft", "text_elements": []}]

    def test_persisted_image_snapshot_matches_native_queue_input(self):
        payload = {"UserInput": {"content": [
            {"type": "text", "text": "caption"},
            {"type": "image", "image_url": "data:image/png;base64,example"},
        ]}}
        self.assertEqual(codex_native_queue.queued_input(json.dumps(payload)), [
            {"type": "text", "text": "caption", "text_elements": []},
            {"type": "image", "url": "data:image/png;base64,example", "detail": None},
        ])

    def test_concurrent_edit_is_not_overwritten(self):
        calls = []

        @contextmanager
        def connection(*_):
            def call(method, params, mutation=False):
                calls.append((method, mutation))
                return {"data": [{"id": "item", "input": self.replacement}]}

            yield call

        with patch.object(codex_native_queue, "_connection", connection):
            with self.assertRaises(codex_native_queue.QueueRPCError) as raised:
                codex_native_queue.queue_operation(
                    "codex", "thread", "update", "item",
                    inputs=self.replacement, expected_input=self.original,
                )

        self.assertEqual(raised.exception.code, "QUEUE_ITEM_CHANGED")
        self.assertEqual(calls, [("thread/queue/list", False)])

    def test_unverifiable_acknowledgement_never_replays_mutation(self):
        calls = []

        @contextmanager
        def connection(*_):
            def call(method, params, mutation=False):
                calls.append((method, mutation))
                if method.endswith("/list"):
                    return {"data": [{"id": "item", "input": self.original}]}
                return {"queuedSubmission": {"id": "wrong-item", "input": self.replacement}}

            yield call

        with patch.object(codex_native_queue, "_connection", connection):
            with self.assertRaises(codex_native_queue.QueueRPCError) as raised:
                codex_native_queue.queue_operation(
                    "codex", "thread", "update", "item",
                    inputs=self.replacement, expected_input=self.original,
                )

        self.assertEqual(raised.exception.stage, "unknown")
        self.assertEqual(calls, [("thread/queue/list", False), ("thread/queue/update", True)])
