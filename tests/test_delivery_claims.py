"""Crash boundaries, queue ownership and confirmed stop. No production homes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bridge.send_receipts import SendReceipts
from bridge.queue_store import export_legacy
from bridge.turn_queue import QueueVersionError, TurnQueueManager
import wb_api


class ClaimsTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(root) / "turn_queues.json"
        self.receipts = SendReceipts(root)
        self.key = ("codex", "thread")

    def restart(self):
        return TurnQueueManager(self.path, sqlite=True)

    def test_json_upgrade_resumes_incomplete_import_and_never_resurrects(self):
        old = TurnQueueManager(self.path)
        for mid in ("a", "b"):
            old.enqueue(*self.key, mid=mid, text=mid, contexts=[{"kind":"file"}], attachments=["img"])
        old.set_paused(*self.key, True)
        before = old.list_items(*self.key)
        with patch("bridge.queue_store.QueueStore._insert_items", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.restart()
        self.assertFalse(self.path.exists())
        self.assertTrue(self.path.with_name("turn_queues.json.v1.bak").exists())
        q = self.restart()
        self.assertEqual(q.list_items(*self.key), before)
        self.assertTrue(q.is_paused(*self.key))
        self.assertIsNone(q.claim(*self.key)[0])
        q.set_paused(*self.key, False)
        first, _ = q.claim(*self.key)
        self.assertTrue(q.settle(*self.key, first, "accepted"))
        self.assertEqual(self.restart().list_items(*self.key), before[1:])

    def test_one_concurrent_claim_and_no_lease_expiry_on_restart(self):
        q = self.restart()
        for mid in ("a", "b"):
            q.enqueue(*self.key, mid=mid, text=mid)
        stale = self.restart()
        with ThreadPoolExecutor(8) as pool:
            claims = [it for it in pool.map(lambda _: q.claim(*self.key)[0], range(32)) if it]
        self.assertEqual([it["mid"] for it in claims], ["a"])
        with self.assertRaises(RuntimeError):
            stale.claim(*self.key)
        q = self.restart()
        first, second = q.list_items(*self.key)
        self.assertTrue(first["deliveryUnknown"])
        self.assertFalse(q.settle(*self.key, claims[0], "rejected"))
        self.assertIsNone(q.claim(*self.key, force=True)[0])
        self.assertEqual(q.pending_sessions("codex"), [])
        with self.assertRaises(QueueVersionError):
            q.set_paused(*self.key, False)
        with self.assertRaises(QueueVersionError):
            q.clear(*self.key)
        with self.assertRaises(QueueVersionError):
            q.extract(*self.key, first["id"])
        q.extract(*self.key, first["id"], expected=first["updatedAt"], dismiss=True)
        q.set_paused(*self.key, False)
        self.assertEqual(q.claim(*self.key)[0]["id"], second["id"])

    def test_version_conflict_and_rollback_on_failed_claim(self):
        q = self.restart()
        q.enqueue(*self.key, mid="a")
        _, _, version = q.snapshot(*self.key)
        q.enqueue(*self.key, mid="b")
        for action in (q.clear, lambda *key, **kw: q.reorder(*key, [], **kw)):
            with self.assertRaises(QueueVersionError):
                action(*self.key, expected=version)
        with patch.object(q._store, "save", side_effect=OSError):
            with self.assertRaises(OSError):
                q.claim(*self.key)
        self.assertEqual(len(q.list_items(*self.key)), 2)
        first, _ = q.claim(*self.key)
        self.assertTrue(q.settle(*self.key, first, "rejected"))
        retry, _ = q.claim(*self.key)
        self.assertFalse(q.settle(*self.key, first, "accepted"))
        self.assertTrue(q.settle(*self.key, retry, "unknown"))
        q.restore_front(*self.key, retry)
        self.assertTrue(q.list_items(*self.key)[0]["deliveryUnknown"])

    def test_rollback_excludes_consumed_and_uncertain(self):
        q = self.restart()
        for mid in ("consumed", "uncertain", "safe"):
            q.enqueue(*self.key, mid=mid, text=mid)
        q.settle(*self.key, q.claim(*self.key)[0], "accepted")
        q.settle(*self.key, q.claim(*self.key)[0], "unknown")
        with tempfile.TemporaryDirectory() as staging:
            snapshot = Path(staging, "review.json")
            self.assertEqual(export_legacy(self.path.parent, snapshot), 1)
            legacy = TurnQueueManager(snapshot)
            self.assertTrue(legacy.is_paused(*self.key))
            self.assertEqual([item["mid"] for item in legacy.list_items(*self.key)], ["safe"])
        with self.assertRaises(ValueError):
            export_legacy(self.path.parent, self.path)

    def test_queue_accept_and_alias_commit_before_http_returns(self):
        q = self.restart()
        data = {"id": "draft-codex-a", "mid": "same", "content": "synthetic message"}

        def enqueue():
            q.transfer_session("codex", data["id"], "thread")
            q.enqueue(*self.key, text=data["content"], mid="same")
            raise SystemExit("process lost")

        with self.assertRaises(SystemExit):
            self.receipts.execute("codex", data, enqueue, str)
        self.assertEqual(self.receipts.lookup(*self.key, "same")["status"], "accepted")
        for sid in ("thread", data["id"]):
            result = self.receipts.execute("codex", dict(data, id=sid), self.fail, str)
            self.assertTrue(result["replayed"])
            self.assertTrue(result["queued"])
        q = self.restart()
        q.settle(*self.key, q.claim(*self.key)[0], "accepted")
        with closing(sqlite3.connect(self.receipts.path)) as db:
            for table in ("queue_items", "queue_claims"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
            receipt = json.loads(db.execute("SELECT receipt FROM sends").fetchone()[0])
            self.assertNotIn("content", receipt["result"])


class WorkBuddyTest(unittest.TestCase):
    def test_missing_or_stale_status_does_not_allow_send(self):
        self.enterContext(patch.object(wb_api, "status", return_value={"state":"ready"}))
        client = self.enterContext(patch.object(wb_api, "client")).return_value
        client.call.side_effect = [TimeoutError(), {}, {"info":{"updatedAt":1,"state":"running"}}]
        for _ in range(3):
            self.assertIsNone(wb_api.is_running("t"))

    def test_stop_needs_confirmation_and_terminal_state(self):
        stop = self.enterContext(patch.object(wb_api, "stop", return_value={"ok":True}))
        self.enterContext(patch.object(wb_api.time, "sleep"))
        with patch.object(wb_api, "is_running", return_value=True):
            with self.assertRaises(ValueError):
                wb_api.require_idle("t")
            stop.assert_not_called()
            with self.assertRaises(ValueError):
                wb_api.require_idle("t", confirm_stop=True, timeout=0)
        with patch.object(wb_api, "is_running", side_effect=[True, None, True, False]) as check:
            wb_api.require_idle("t", confirm_stop=True)
            self.assertEqual(check.call_count, 4)
