"""Synthetic histories only. Set BRIDGE_HISTORY_BENCH=1 to run 30 hot/cold samples."""
import http.client
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import statistics
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from bridge.history_tail import TurnCache
from bridge.sync import SseReplayBuffer, transcript_page


def sqlite_fixture(size):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE thread_items(thread_id, rollout_ordinal INTEGER, item_type, "
               "item_json, created_at_ms INTEGER, PRIMARY KEY(thread_id, rollout_ordinal))")
    db.executemany("INSERT INTO thread_items VALUES(?,?,?,?,?)", (row(i) for i in range(size)))
    db.commit()
    return db


def row(i):
    if i % 2:
        kind, content = "agentMessage", {"text": f"回答 {i}"}
    else:
        kind, content = "userMessage", {"content": [{"type": "text", "text": f"问题 {i}"}]}
    return "demo", i, kind, json.dumps(content, ensure_ascii=False), 1700000000000 + i


class TestHistorySync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="bridge-history-")
        cls.addClassCleanup(tmp.cleanup)
        cls.directory = Path(tmp.name)
        copied = cls.directory / "agy_bridge.py"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "agy_bridge.py", copied)
        spec = importlib.util.spec_from_file_location("bridge_history_under_test", copied)
        cls.bridge = importlib.util.module_from_spec(spec)
        popen = subprocess.Popen.__init__
        try:
            spec.loader.exec_module(cls.bridge)
        finally:
            subprocess.Popen.__init__ = popen

    def setUp(self):
        self.ix = Mock()
        self.enterContext(patch.multiple(self.bridge, _codex_prefs_get=lambda _: {}, _ix_mgr=lambda: self.ix,
                                         _codex_turn_cache=TurnCache()))

    def test_paging(self):
        rows = [{"idx": i} for i in range(10000)]
        for q, bounds in [({}, (9988, 10000)), ({"before_idx": ["6"]}, (0, 6)),
                          ({"around_idx": ["301"]}, (295, 307)), ({"around_idx": ["0"]}, (0, 12)),
                          ({"after_idx": ["8999"]}, (9000, 10000)), ({"before_idx": ["0"]}, (0, 0))]:
            page = transcript_page(rows, q, 12)
            a, b = bounds
            self.assertEqual(page["messages"], rows[a:b])
            self.assertEqual(page["totalCount"], 10000)
            self.assertEqual((page["hasBefore"], page["hasAfter"]), (a > 0, b < 10000))
            self.assertEqual(page["delta"], "after_idx" in q)

    def test_incremental_sqlite_keeps_absolute_indexes_and_reconciles_mutations(self):
        db = sqlite_fixture(1000)
        self.addCleanup(db.close)
        read = self.bridge._items_from_sqlite
        rows, _, _ = read(db, "demo", None)
        rows[0]["text"] = "must not leak"
        db.execute("UPDATE thread_items SET item_json=? WHERE rollout_ordinal=999", ('{"text":"edited"}',))
        db.executemany("INSERT INTO thread_items VALUES(?,?,?,?,?)", (row(i) for i in range(1000, 1002)))
        with patch.object(self.bridge.json, "loads", wraps=json.loads) as decode:
            page = read(db, "demo", 12)[0]
            self.assertEqual(decode.call_count, 6)
        self.assertEqual([m["idx"] for m in page], list(range(990, 1002)))
        self.assertEqual(page[-3]["text"], "edited")
        self.assertEqual(read(db, "demo", None), read(db, "demo", None, full=True))
        db.execute("UPDATE thread_items SET item_json=? WHERE rollout_ordinal=51", ('{"text":"edit"}',))
        self.assertEqual(read(db, "demo", None)[0][51]["text"], "edit")
        db.execute("DELETE FROM thread_items WHERE rollout_ordinal=46")
        self.assertEqual(read(db, "demo", None), read(db, "demo", None, full=True))
        db.execute("DELETE FROM thread_items WHERE rollout_ordinal>10")
        self.assertEqual(read(db, "demo", None)[0][-1]["idx"], 10)

    def test_read_only_approvals_and_full_text(self):
        db = sqlite_fixture(8)
        self.addCleanup(db.close)
        body = "x" * 201000
        db.execute("UPDATE thread_items SET item_type='plan',item_json=? WHERE rollout_ordinal=7",
                   (json.dumps({"text": body}),))
        with patch.object(self.bridge, "_codex_prefs_get", return_value={"mode": "plan"}):
            result = self.bridge._items_from_sqlite(db, "demo", None, history_only=True)
        self.assertEqual(result[0][-1]["text"], body)
        self.assertFalse(self.ix.mock_calls)

    def test_search_to_http_page_uses_original_indices_and_never_updates_a_turn(self):
        import attachments
        import wb_api
        from bridge.reading import Reading
        b = self.bridge
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="bridge-read-page-")))
        path = root / "transcript.jsonl"
        path.write_text("\n".join(json.dumps({
            "type": "PLANNER_RESPONSE" if i % 2 else "USER_INPUT", "source": "USER_EXPLICIT",
            "created_at": f"2026-01-01T00:00:0{i}Z", "content": f"正文 {i}",
        }) for i in range(8)), encoding="utf8")

        def conn():
            state, db = sqlite3.connect(":memory:"), sqlite_fixture(8)
            state.row_factory = sqlite3.Row
            state.execute("CREATE TABLE threads(id, rollout_path)")
            state.execute("INSERT INTO threads VALUES('demo','')")
            db.execute("UPDATE thread_items SET item_type='plan' WHERE rollout_ordinal=7")
            return state, db

        client = Mock()
        client.call.return_value = {"info": {"id": "demo"}, "history": {"requests": [
            {"timestamp": str(1700000000000 + i), "state": "completed",
             "userMessage": {"content": [{"type": "text", "text": f"请求 {i}"}]},
             "assistantMessage": {"content": [{"type": "text", "text": f"正文 {i * 2 + 1}"}]}}
            for i in range(4)]}}
        self.enterContext(patch.multiple(wb_api, require_ready=lambda: None, client=lambda: client))
        self.enterContext(patch.object(attachments, "get_msg_attachments", return_value=[]))
        forbidden = Mock(side_effect=AssertionError("read-only page attempted a live operation"))
        stale = {"agy:demo": {"interrupted_ms": 1000}}
        self.enterContext(patch.multiple(
            b, codex_conn=conn, _codex_prefs_get=lambda _: {"mode": "plan"}, _agy_prefs_get=lambda _: {},
            _agy_transcript_path=lambda _: str(path), _agy_is_running=lambda _: False,
            _agy_is_externally_running=lambda _: False, _agy_progress_info=lambda _: (50000, ""),
            _interrupted_cache=stale, _save_interrupted_map=forbidden, _queue_state_dict=forbidden,
            _codex_unconfirmed_submissions=forbidden, _agy_single_session_meta=forbidden,
            _codex_single_session_meta=forbidden,
        ))
        reading = Reading(root, lambda _: [{"id": "demo", "msgCount": 8}], b._history_items)

        class Handler(b.Handler):
            def _maybe_handle_web_proxy(self, method):
                return False

        server = b.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        browser = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        self.addCleanup(browser.close)
        for agent, prefix, query in [("codex", "/api/codex", "回答 3"), ("agy", "/api", "正文 3"),
                                     ("workbuddy", "/api/workbuddy", "正文 3")]:
            with self.subTest(agent=agent):
                hit, = reading.search({"agent": agent, "q": query})["items"]
                self.assertEqual(hit["idx"], 3)
                for cursor, indexes in [("around_idx", [2, 3, 4]), ("before_idx", [0, 1, 2])]:
                    browser.request("GET", f"{prefix}/transcript/demo?limit=3&{cursor}={hit['idx']}")
                    response = browser.getresponse()
                    result = json.loads(response.read())
                    self.assertEqual(response.status, 200, result)
                    self.assertEqual([m["idx"] for m in result["messages"]], indexes)
                    self.assertEqual(result["totalCount"], 8)
                    if cursor == "around_idx":
                        found = result["messages"][1]
                        self.assertEqual((found["ts"], found["text"]), (hit["ts"], query))
                        self.assertGreater(hit["ts"], 0)
                    self.assertNotIn("live", result)
                    self.assertNotIn("queuedMessages", result)
        self.assertEqual(stale["agy:demo"]["interrupted_ms"], 1000)
        self.assertFalse(self.ix.mock_calls)
        self.assertFalse(forbidden.mock_calls)
        self.assertEqual({call.args[0] for call in client.call.call_args_list}, {"conversationGet"})

    def test_jsonl_partial_line_and_truncation(self):
        path = self.directory / "fixture.jsonl"
        def line(i):
            payload = {"type": "message", "role": "assistant" if i % 2 else "user",
                       "content": [{"type": "text", "text": "正文 " + str(i)}]}
            return (json.dumps({"type": "response_item", "payload": payload}, ensure_ascii=False) + "\r\n").encode()
        path.write_bytes(b"".join(line(i) for i in range(100)) + line(100)[:38])
        read = self.bridge._items_from_rollout
        self.assertEqual(read(str(path), None)[0][-1]["idx"], 99)
        with path.open("ab") as stream:
            stream.write(line(100)[38:])
        with patch.object(self.bridge.json, "loads", wraps=json.loads) as decode:
            self.assertEqual(read(str(path), None)[0][-1]["text"], "正文 100")
            self.assertEqual(decode.call_count, 5)
        path.write_bytes(line(0) + line(1))
        self.assertEqual(read(str(path), None), read(str(path), None, full=True))

    def test_replay_cannot_cross_restart_turn_or_gap(self):
        buf = SseReplayBuffer(maxlen=2)
        first, _ = buf.record("demo", {"type": "delta"})
        self.assertLess(first, 2 ** 53)
        buf.record("demo", {"type": "delta"})
        self.assertEqual(len(buf.replay_since("demo", first)[1]), 1)
        self.assertFalse(buf.replay_since("demo", first + 3)[0])
        for _ in range(2):
            buf.record("demo", {"type": "step"})
        self.assertFalse(buf.replay_since("demo", first)[0])
        terminal, _ = buf.record("demo", {"type": "done"})
        buf.record("demo", {"type": "delta"})
        self.assertFalse(buf.replay_since("demo", terminal)[0])
        fresh = SseReplayBuffer()
        fresh.record("demo", {"type": "delta"})
        self.assertFalse(fresh.replay_since("demo", terminal)[0])

    def test_one_codex_snapshot_for_three_mobile_subscribers(self):
        bridge = self.bridge
        handler = object.__new__(bridge.Handler)
        barrier = threading.Barrier(3, timeout=4)
        events = []
        def receive(snapshot):
            events.append(snapshot)
            barrier.wait()
            raise BrokenPipeError()
        def subscribe():
            try:
                handler._serve_codex_desktop_sse("demo", receive)
            except BrokenPipeError:
                pass
        transcript = Mock(return_value={"live": "running", "liveSource": "desktop", "liveSteps": [{"id": 1}]})
        with patch.multiple(bridge, _codex_is_running=lambda _: False, _codex_desktop_run_state=lambda _: True,
                            codex_transcript=transcript, _queue_state_dict=lambda *_: {}):
            threads = [threading.Thread(target=subscribe) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(6)
        self.assertEqual(len(events), 3)
        self.assertTrue(all(ev["steps"][0]["id"] == 1 for ev in events))
        self.assertEqual(transcript.call_count, 1)
        self.assertFalse(bridge._desktop_observers._active)

    @unittest.skipUnless(os.getenv("BRIDGE_HISTORY_BENCH"), "opt-in benchmark")
    def test_history_benchmark(self):
        for size in (100, 1000, 10000):
            db = sqlite_fixture(size)
            self.addCleanup(db.close)
            read = self.bridge._items_from_sqlite
            read(db, "demo", 12)
            for kind in ("cold", "hot", "append"):
                times = []
                for i in range(30):
                    if kind == "cold":
                        self.bridge._codex_turn_cache = TurnCache()
                    if kind == "append":
                        db.execute("INSERT INTO thread_items VALUES(?,?,?,?,?)", row(size + i))
                        db.commit()
                    start = time.perf_counter()
                    page = read(db, "demo", 12)[0]
                    times.append(1000 * (time.perf_counter() - start))
                    self.assertEqual(len(page), 12)
                print(size, kind, "median=%.3f ms p95=%.3f ms" % (statistics.median(times), sorted(times)[28]))
