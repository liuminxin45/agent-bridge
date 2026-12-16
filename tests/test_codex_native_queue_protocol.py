import io
import json
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from bridge import codex_native_queue


class NativeQueueTests(unittest.TestCase):
    def setUp(self):
        self.original = [{"type": "text", "text": "old draft", "text_elements": []}]
        self.replacement = [{"type": "text", "text": "new draft", "text_elements": []}]
        self.client_id = "0f7a08dd-f9ff-48d1-8200-749c6bdd69d3"

    @contextmanager
    def add_rpc(self, reply):
        # Exercise the real JSON-RPC reader and EOF handling, without a Codex session.
        process = Mock()
        process.poll.return_value = None
        lines = [json.dumps({"id": 1, "result": {}})]
        if reply is not None:
            lines.append(json.dumps({"id": 2, **reply}))
        process.stdout = io.StringIO("\n".join(lines))
        with patch.object(codex_native_queue.subprocess, "Popen", return_value=process) as spawn:
            yield process
        spawn.assert_called_once()
        requests = [json.loads(call.args[0]) for call in process.stdin.write.call_args_list]
        self.assertEqual([request["method"] for request in requests], [
            "initialize", "initialized", "thread/queue/add",
        ])

    def test_add_text_and_local_image_without_resuming(self):
        inputs = [{"type": "text", "text": "手机发来的消息"}]
        saved = [{**inputs[0], "text_elements": []}]
        for with_image in (False, True):
            if with_image:
                inputs.append({"type": "localImage", "path": "photo.png"})
                saved.append({"type": "image", "url": "data:image/png;base64,example", "detail": None})
            result = {"queuedSubmission": {
                "id": "native-id", "clientUserMessageId": self.client_id, "input": saved,
            }}
            with self.subTest(with_image=with_image), self.add_rpc({"result": result}) as process:
                self.assertEqual(codex_native_queue.queue_operation(
                    "codex", "thread", "add", client_id=self.client_id, inputs=inputs,
                ), result)
                sent = json.loads(process.stdin.write.call_args.args[0])
                self.assertEqual(sent["params"], {
                    "threadId": "thread", "clientUserMessageId": self.client_id, "input": inputs,
                })

    def test_add_requires_valid_client_id_and_inputs_before_launch(self):
        with patch.object(codex_native_queue, "_connection") as connect:
            for client, inputs in ((None, self.original), (" ", self.original), (3, self.original),
                                   (self.client_id, []), (self.client_id, [None]), (self.client_id, [{}])):
                with self.subTest(client=client, inputs=inputs), self.assertRaises(ValueError):
                    codex_native_queue.queue_operation("codex", "thread", "add", client_id=client, inputs=inputs)
            connect.assert_not_called()

    def test_add_does_not_replay_unconfirmed_or_rejected_requests(self):
        item = {"id": "native-id", "clientUserMessageId": self.client_id, "input": self.original}
        for reply, stage in [
            (None, "unknown"),
            ({"error": {"code": -32603}}, "unknown"),
            ({"error": {"code": -32601}}, "unavailable"),
            ({"error": {"code": -32602}}, "rejected"),
            ({"result": {}}, "unknown"),
            ({"result": {"queuedSubmission": {**item, "id": ""}}}, "unknown"),
            ({"result": {"queuedSubmission": {**item, "clientUserMessageId": "other"}}}, "unknown"),
            ({"result": {"queuedSubmission": {**item, "input": self.replacement}}}, "unknown"),
            ({"result": {"queuedSubmission": {**item, "input": []}}}, "unknown"),
        ]:
            with self.subTest(reply=reply), self.add_rpc(reply):
                with self.assertRaises(codex_native_queue.QueueRPCError) as raised:
                    codex_native_queue.queue_operation(
                        "codex", "thread", "add", client_id=self.client_id, inputs=self.original,
                    )
                self.assertEqual(raised.exception.stage, stage)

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
