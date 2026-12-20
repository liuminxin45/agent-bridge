"""Durable send reservations. Only the target Bridge can acknowledge a send."""

from contextlib import closing
import hashlib
import json
import os
import sqlite3
import time


class SendReceipts:
    # Clients must never replay missing receipts from outside this window.
    retention = 7 * 86400

    def __init__(self, directory):
        self.path = os.path.join(directory, "send_receipts.sqlite3")

    def _open(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("""CREATE TABLE IF NOT EXISTS sends (
            agent TEXT, sid TEXT, mid TEXT, stamp INTEGER NOT NULL,
            fingerprint TEXT NOT NULL, receipt TEXT NOT NULL,
            PRIMARY KEY (agent, sid, mid))""")
        return db

    @staticmethod
    def _key(agent, sid, mid):
        if (agent not in ("codex", "agy", "workbuddy") or not isinstance(sid, str)
                or not 0 < len(sid) <= 512 or not isinstance(mid, str) or not 0 < len(mid) <= 160):
            raise ValueError("无效的消息标识")
        return agent, sid, mid

    def lookup(self, agent, sid, mid):
        key = self._key(agent, sid, mid)
        with closing(self._open()) as db:
            row = db.execute("SELECT receipt FROM sends WHERE agent=? AND sid=? AND mid=?", key).fetchone()
        return json.loads(row[0]) if row else {"status": "missing"}

    def execute(self, agent, data, send, on_error):
        """Reserve before dispatch, survive lost responses and process restarts.

        An abandoned reservation is deliberately not replayable. A crash after
        dispatch and before receipt commit is indistinguishable from a lost ack.
        Never store prompts, attachment paths, queue snapshots or error details.
        """
        mid = str(data.get("mid") or "")
        if not mid:  # legacy clients
            return send()
        key = self._key(agent, data["id"], mid)
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        stamp = int(time.time())
        with closing(self._open()) as db, db:
            db.execute("DELETE FROM sends WHERE stamp < ?", (stamp - self.retention,))
            owned = db.execute("INSERT OR IGNORE INTO sends VALUES (?,?,?,?,?,?)",
                               (*key, stamp, fingerprint, '{"status":"pending"}')).rowcount
            if not owned:
                prior, receipt = db.execute(
                    "SELECT fingerprint, receipt FROM sends WHERE agent=? AND sid=? AND mid=?", key
                ).fetchone()
                if prior != fingerprint:
                    return {"ok": False, "code": "MESSAGE_CONFLICT", "error": "消息编号已用于其他内容"}
                replay = json.loads(receipt)
                return {"ok": replay["status"] == "accepted", "mid": mid, "replayed": True,
                        "receiptState": replay["status"], **replay.get("result", {})}

        try:
            result = send()
            state = "accepted" if result.get("ok") else "rejected"
        except Exception as exc:
            result = on_error(exc)
            # A transport exception may have happened after the agent accepted.
            state = "rejected" if isinstance(exc, ValueError) else "unknown"
        summary = {k: result[k] for k in ("id", "queued", "steered", "interrupted",
                                         "transport", "deliveryUnknown") if k in result}
        try:
            with closing(self._open()) as db, db:
                db.execute("UPDATE sends SET receipt=? WHERE agent=? AND sid=? AND mid=?",
                           (json.dumps({"status": state, "result": summary}), *key))
        except (OSError, sqlite3.Error):
            # The pending reservation still blocks duplicates. Preserve the
            # actual reply if the caller is online to receive it.
            pass
        return {**result, "mid": mid, "receiptState": state}
