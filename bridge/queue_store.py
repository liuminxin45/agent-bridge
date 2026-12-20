"""Durable hand-off of Bridge-owned queue items. Native queues stay external."""
import hashlib
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

from .send_receipts import SendReceipts


class QueueStore:
    """One active supervisor. A stale mirror can never claim a second time."""

    def __init__(self, legacy):
        self.legacy = Path(legacy)
        self.receipts = SendReceipts(str(self.legacy.parent))
        self.revisions = {}

    def load(self):
        queues, paused, claims = {}, set(), {}
        with closing(self.receipts._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS queue_sessions (
                agent TEXT, sid TEXT, revision INTEGER NOT NULL, paused INTEGER NOT NULL,
                PRIMARY KEY(agent,sid))""")
            db.execute("""CREATE TABLE IF NOT EXISTS queue_items (
                agent TEXT, sid TEXT, position INTEGER, payload TEXT NOT NULL,
                PRIMARY KEY(agent,sid,position))""")
            db.execute("""CREATE TABLE IF NOT EXISTS queue_claims (
                agent TEXT, sid TEXT, token TEXT, payload TEXT NOT NULL,
                PRIMARY KEY(agent,sid))""")
            db.execute("""CREATE TABLE IF NOT EXISTS queue_imports (
                batch TEXT PRIMARY KEY, digest TEXT UNIQUE, stamp INTEGER NOT NULL)""")
            self._migrate(db)
            for ag, sid, version, hold in db.execute("SELECT * FROM queue_sessions"):
                self.revisions[ag, sid] = version
                if hold:
                    paused.add((ag, sid))
            for ag, sid, _, payload in db.execute("SELECT * FROM queue_items ORDER BY position"):
                queues.setdefault((ag, sid), []).append(json.loads(payload))
            for ag, sid, token, payload in db.execute("SELECT * FROM queue_claims"):
                claim = json.loads(payload)
                if token != claim.get("_claim"):
                    raise ValueError("队列领取记录不一致")
                claims[ag, sid] = claim
        return queues, paused, claims

    def _migrate(self, db):
        # Rename first. A crash before COMMIT resumes from the same immutable
        # backup, and a committed migration never reloads consumed messages.
        backup = self.legacy.with_name(self.legacy.name + ".v1.bak")
        migrated = db.execute("SELECT 1 FROM queue_imports LIMIT 1").fetchone()
        if migrated:
            if self.legacy.exists():
                raise RuntimeError("检测到旧版队列重新写入，请暂停派发并核对队列")
            return
        if backup.exists() and self.legacy.exists():
            raise RuntimeError("新旧队列并存，无法自动确认交接")
        if self.legacy.exists():
            os.rename(self.legacy, backup)
        raw = backup.read_bytes() if backup.exists() else b'{"queues":{},"paused":[]}'
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data.get("queues"), dict) or not isinstance(data.get("paused", []), list):
            raise ValueError("旧版队列结构不完整")
        for key, items in data["queues"].items():
            agent, sid = key.split(":", 1)
            ids = [item["id"] for item in items]
            mids = [i["mid"] for i in items if i.get("mid")]
            if (not agent or not sid or not all(ids) or len(ids) != len(set(ids))
                    or len(mids) != len(set(mids))):
                raise ValueError("旧版队列标识异常，请核对后迁移")
            db.execute("INSERT INTO queue_sessions VALUES (?,?,1,?)",
                       (agent, sid, key in data.get("paused", [])))
            self._insert_items(db, (agent, sid), items)
            saved = [json.loads(r[0]) for r in db.execute(
                "SELECT payload FROM queue_items WHERE agent=? AND sid=? ORDER BY position", (agent, sid))]
            if saved != items:
                raise ValueError("队列迁移校验失败")
        db.execute("INSERT INTO queue_imports VALUES (?,?,?)",
                   (uuid.uuid4().hex, hashlib.sha256(raw).hexdigest(), int(time.time())))

    @staticmethod
    def _insert_items(db, key, items):
        for position, item in enumerate(items):
            db.execute("INSERT INTO queue_items VALUES (?,?,?,?)", (*key, position, json.dumps(item)))
            if item.get("mid"):
                # Commit the reservation and payload atomically. A lost HTTP
                # response cannot turn a durable enqueue into a pending send.
                result = {"status": "accepted", "result": {"queued": True, "id": key[1]}}
                db.execute("""UPDATE sends SET receipt=? WHERE agent=? AND sid=? AND mid=?
                              AND receipt='{"status":"pending"}'""",
                           (json.dumps(result), *key, item["mid"]))

    def save(self, keys, queues, paused, claims, alias=None):
        updated = {}
        with closing(self.receipts._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if alias:
                (ag, draft), (_, real) = alias
                db.execute("INSERT OR IGNORE INTO session_aliases VALUES (?,?,?)", (ag, draft, real))
                if db.execute("SELECT sid FROM session_aliases WHERE agent=? AND draft=?",
                              (ag, draft)).fetchone()[0] != real:
                    raise ValueError("草稿已绑定另一会话")
                db.execute("UPDATE sends SET sid=? WHERE agent=? AND sid=?", (real, ag, draft))
            for key in set(keys):
                rev = self.revisions.get(key, 0)
                db.execute("INSERT OR IGNORE INTO queue_sessions VALUES (?,?,0,0)", key)
                if not db.execute("""UPDATE queue_sessions SET revision=revision+1, paused=?
                                    WHERE agent=? AND sid=? AND revision=?""",
                                  (key in paused, *key, rev)).rowcount:
                    raise RuntimeError("队列写入者已变更，已停止派发")
                updated[key] = rev + 1
                db.execute("DELETE FROM queue_items WHERE agent=? AND sid=?", key)
                db.execute("DELETE FROM queue_claims WHERE agent=? AND sid=?", key)
                self._insert_items(db, key, queues.get(key, ()))
                if key in claims:
                    claim = claims[key]
                    db.execute("INSERT INTO queue_claims VALUES (?,?,?,?)",
                               (*key, claim["_claim"], json.dumps(claim)))
        self.revisions.update(updated)


def export_legacy(directory, destination):
    """After drain, stage only definitely unclaimed items for manual review.

    Never writes the live queue or reverses the import marker. A session with
    outstanding claims stays paused even if the next item is safe to export.
    """
    db_path = Path(directory, "send_receipts.sqlite3").resolve()
    output = Path(destination).resolve()
    if output.name.lower() == "turn_queues.json" or output.is_relative_to(db_path.parent):
        raise ValueError("回退快照应保存在数据目录外，且不能直接覆盖活动队列")
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        queues, paused = {}, set()
        for ag, sid, payload, held, claimed in db.execute("""
                SELECT i.agent, i.sid, i.payload, s.paused, c.token
                FROM queue_items i JOIN queue_sessions s USING(agent,sid)
                LEFT JOIN queue_claims c USING(agent,sid)
                ORDER BY i.agent, i.sid, i.position"""):
            key = f"{ag}:{sid}"
            item = json.loads(payload)
            if item.get("_claim") or item.get("deliveryUnknown"):
                raise ValueError("待核对消息混入可派发队列，已停止导出")
            queues.setdefault(key, []).append(item)
            if held or claimed:
                paused.add(key)
    with output.open("x", encoding="utf-8") as stream:
        json.dump({"queues": queues, "paused": sorted(paused)}, stream, ensure_ascii=False)
    return sum(map(len, queues.values()))
