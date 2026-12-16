"""Submit and manage Codex-owned pending messages via its app-server protocol."""

import json
import queue
import subprocess
import threading
import time
from contextlib import contextmanager


class QueueRPCError(RuntimeError):
    """Identify whether Codex received, rejected, or may have acted on a request."""

    def __init__(self, stage, code, message):
        super().__init__(message)
        self.stage = stage
        self.code = code


def queued_input(payload_json):
    """Convert the persisted UserInput envelope to app-server input blocks."""
    payload = json.loads(payload_json)
    blocks = payload["UserInput"]["content"]
    if not isinstance(blocks, list) or not all(isinstance(block, dict) for block in blocks):
        raise ValueError("invalid Codex queue input")
    inputs = []
    for block in blocks:
        kind = block.get("type")
        if kind == "image":
            inputs.append({"type": "image", "url": block["image_url"], "detail": block.get("detail")})
        elif kind == "text":
            inputs.append({"type": "text", "text": block["text"], "text_elements": block.get("text_elements", [])})
        else:
            inputs.append(block)
    return inputs


@contextmanager
def _connection(executable, env, timeout):
    try:
        process = subprocess.Popen(
            [executable, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as error:
        raise QueueRPCError("unavailable", "QUEUE_RPC_UNAVAILABLE", "无法启动 Codex 队列服务") from error

    replies = queue.Queue()

    def read():
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and "id" in message and "method" not in message:
                    replies.put(message)
        finally:
            replies.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    request_id = 0

    def send(message):
        process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        process.stdin.flush()

    def call(method, params, *, mutation=False):
        nonlocal request_id
        if deadline <= time.monotonic() or process.poll() is not None:
            raise QueueRPCError("unavailable", "QUEUE_RPC_UNAVAILABLE", "Codex 队列服务未就绪")
        request_id += 1
        try:
            send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            while True:
                response = replies.get(timeout=max(0, deadline - time.monotonic()))
                if response is None:
                    raise EOFError
                if response.get("id") == request_id:
                    break
        except (queue.Empty, OSError, EOFError) as error:
            if mutation:
                raise QueueRPCError("unknown", "QUEUE_OUTCOME_UNKNOWN", "Codex 尚未确认队列操作，请核对最新队列") from error
            raise QueueRPCError("unavailable", "QUEUE_RPC_UNAVAILABLE", "无法读取 Codex 队列") from error
        if "error" in response:
            error = response.get("error") or {}
            if not isinstance(error, dict):
                error = {}
            rpc_code = error.get("code")
            detail = str(error.get("message") or "")
            if "queued submission not found" in detail.lower():
                raise QueueRPCError("conflict", "QUEUE_ITEM_GONE", "排队消息已开始或已移除")
            # Internal errors may follow a successful write but precede the RPC acknowledgement.
            if mutation and rpc_code not in (-32600, -32601, -32602):
                raise QueueRPCError("unknown", "QUEUE_OUTCOME_UNKNOWN", "Codex 尚未确认队列操作，请核对最新队列")
            if rpc_code == -32601:
                raise QueueRPCError("unavailable", "QUEUE_RPC_UNSUPPORTED", "此 Codex 版本暂不支持队列操作")
            raise QueueRPCError("rejected", "QUEUE_RPC_REJECTED", "Codex 拒绝了队列操作")
        result = response.get("result")
        if not isinstance(result, dict):
            if mutation:
                raise QueueRPCError("unknown", "QUEUE_OUTCOME_UNKNOWN", "Codex 返回了无法核对的操作回执")
            raise QueueRPCError("unavailable", "QUEUE_RPC_UNAVAILABLE", "Codex 返回了无法识别的队列")
        return result

    try:
        call("initialize", {
            "clientInfo": {"name": "agent-bridge", "version": "1.0"},
            "capabilities": {"experimentalApi": True},
        })
        try:
            send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        except OSError as error:
            raise QueueRPCError("unavailable", "QUEUE_RPC_UNAVAILABLE", "Codex 队列服务未就绪") from error
        yield call
    finally:
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        reader.join(timeout=1)
        if not reader.is_alive():
            process.stdout.close()


def _matches_submission(item, client_id, inputs):
    """Verify an add acknowledgement without comparing local files to inline data."""
    if (not isinstance(item, dict) or item.get("clientUserMessageId") != client_id
            or not isinstance(item.get("id"), str) or not item["id"].strip()):
        return False
    received = item.get("input")
    if not isinstance(received, list) or len(received) != len(inputs):
        return False
    for sent, saved in zip(inputs, received):
        if not isinstance(saved, dict):
            return False
        if sent["type"] == "localImage" and saved.get("type") == "image":
            # Codex can materialize a local image when persisting the queue.
            if not (saved.get("url") or saved.get("fileId")):
                return False
        elif any(saved.get(key) != value for key, value in sent.items()):
            return False
    return True


def queue_operation(executable, thread_id, action, item_id=None, *,
                    client_id=None, inputs=None, expected_input=None, env=None, timeout=12):
    """Run queue RPCs without resuming the thread or acquiring its writer lock.

    The protocol has no revision parameter. Checking the previous input detects
    edits already visible when the request starts. Codex owns any concurrent
    removal or dispatch. A missing acknowledgement is never retried here.
    """
    if action not in ("list", "add", "update", "delete"):
        raise ValueError("unsupported Codex queue operation")
    if not executable or not isinstance(thread_id, str) or not thread_id:
        raise QueueRPCError("unavailable", "QUEUE_RPC_UNAVAILABLE", "无法定位 Codex 队列")
    if action == "add":
        if not isinstance(client_id, str) or not client_id.strip():
            raise ValueError("missing Codex client message ID")
        if item_id is not None or expected_input is not None:
            raise ValueError("cannot add to an existing Codex queue item")
        if not isinstance(inputs, list) or not inputs or not all(
            isinstance(block, dict) and isinstance(block.get("type"), str) and block["type"]
            for block in inputs
        ):
            raise ValueError("invalid Codex queue input")
    if action in ("update", "delete") and (not isinstance(item_id, str) or not item_id):
        raise ValueError("missing Codex queue item ID")
    if action == "update" and (not isinstance(inputs, list) or not inputs):
        raise ValueError("missing replacement queue input")

    params = {"threadId": thread_id}
    with _connection(executable, env, timeout) as call:
        if action == "list":
            return call("thread/queue/list", params)
        if action == "add":
            params.update(clientUserMessageId=client_id, input=inputs)
            result = call("thread/queue/add", params, mutation=True)
            if not _matches_submission(result.get("queuedSubmission"), client_id, inputs):
                raise QueueRPCError("unknown", "QUEUE_OUTCOME_UNKNOWN", "Codex 返回了无法核对的入队回执")
            return result

        if expected_input is not None:
            cursor = None
            seen = set()
            while True:
                result = call("thread/queue/list", {**params, "cursor": cursor, "limit": 100})
                items = result.get("data")
                if not isinstance(items, list):
                    raise QueueRPCError("unavailable", "QUEUE_RPC_UNAVAILABLE", "无法核对 Codex 队列")
                previous = next((item for item in items if isinstance(item, dict) and item.get("id") == item_id), None)
                if previous is not None:
                    if previous.get("input") != expected_input:
                        raise QueueRPCError("conflict", "QUEUE_ITEM_CHANGED", "排队消息已更新，请核对后重试")
                    break
                cursor = result.get("nextCursor")
                if cursor is None:
                    raise QueueRPCError("conflict", "QUEUE_ITEM_GONE", "排队消息已开始或已移除")
                if not isinstance(cursor, str) or cursor in seen:
                    raise QueueRPCError("unavailable", "QUEUE_RPC_UNAVAILABLE", "无法核对 Codex 队列")
                seen.add(cursor)

        params["queuedSubmissionId"] = item_id
        if action == "update":
            params["input"] = inputs
        result = call("thread/queue/" + action, params, mutation=True)
        if action == "delete":
            if result.get("deleted") is False:
                raise QueueRPCError("conflict", "QUEUE_ITEM_GONE", "排队消息已开始或已移除")
            valid = result.get("deleted") is True
        else:
            item = result.get("queuedSubmission")
            # Codex materializes local image paths into data URLs before returning.
            valid = isinstance(item, dict) and item.get("id") == item_id and isinstance(item.get("input"), list)
        if not valid:
            raise QueueRPCError("unknown", "QUEUE_OUTCOME_UNKNOWN", "Codex 返回了无法核对的操作回执")
        return result
