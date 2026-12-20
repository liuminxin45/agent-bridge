"""Small process-local cache of complete turns from read-only Codex sources."""

import os
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass


@dataclass
class _Prefix:
    rows: tuple
    cursor: object
    witness: object
    birth: float
    cost: int
    revision: object
    tip: object


def _cost(row):
    # Bound both plain text and turns containing many steps or rich payloads.
    return 512 + 4 * len(row.get("text") or "") + sum(
        4 * len(str(row[k])) for k in ("steps", "attachments", "planReview") if k in row
    )


class TurnCache:
    """Reparse the two newest turns, including unfinished tools and partial lines.

    A checkpoint is always *before* an accepted user message. Nothing from
    pending model output or a partially written JSON line becomes a checkpoint.
    Keep native handles out of the cache for on-disk databases.
    """
    def __init__(self, capacity=8, max_cost=48 * 1024 * 1024, lifetime=120):
        self._capacity = capacity
        self._max_cost = max_cost
        self._lifetime = lifetime
        self._entries = OrderedDict()
        self._lock = threading.Lock()
        self._stripes = [threading.Lock() for _ in range(32)]

    def read(self, key, revision, get_tip, witness, parse, limit):
        with self._stripes[hash(key) % len(self._stripes)]:
            now = time.monotonic()
            with self._lock:
                for old, entry in list(self._entries.items()):
                    if now - entry.birth > self._lifetime:
                        self._entries.pop(old)
                hit = self._entries.pop(key, None)
            current_tip = get_tip()
            if hit and (hit.revision != revision or current_tip != hit.tip):
                # A changed source with an unchanged last record cannot be
                # explained by an append. Rebuild rather than trusting an edit
                # somewhere in the middle, including edits of equal length.
                if current_tip == hit.tip or witness(hit.cursor) != hit.witness:
                    hit = None
            prefix = hit.rows if hit else ()
            anchors = deque(maxlen=2)
            tail, steps, count = parse(hit.cursor if hit else None, anchors, len(prefix))
            if hit and (not anchors or (len(anchors) < 2 and anchors[0][0])):
                # The checkpoint disappeared during a rollback or compaction.
                prefix, hit = (), None
                anchors.clear()
                tail, steps, count = parse(None, anchors, 0)
            for i, msg in enumerate(tail, len(prefix)):
                msg["idx"] = i
            if len(anchors) == 2:
                cut, cursor = anchors[0]
                if cut or hit:
                    cost = (hit.cost if hit else 0) + sum(_cost(m) for m in tail[:cut])
                    if cost <= self._max_cost:
                        saved = prefix + tuple(dict(m) for m in tail[:cut])
                        stamp = witness(cursor) if cut else hit.witness
                        if stamp is not None:
                            entry = _Prefix(saved, cursor, stamp, hit.birth if hit else now, cost, revision, current_tip)
                            with self._lock:
                                self._entries[key] = entry
                                while (len(self._entries) > self._capacity or
                                       sum(v.cost for v in self._entries.values()) > self._max_cost):
                                    self._entries.popitem(last=False)
            # Only the requested range needs mutable dicts for attachment and
            # receipt reconciliation. Historical indices stay absolute.
            if limit is not None and len(tail) >= limit:
                return tail[-limit:], steps, count
            start = 0 if limit is None else max(0, len(prefix) + len(tail) - limit)
            return [dict(m) for m in prefix[start:]] + tail, steps, count

    def sqlite(self, db, sid, mode, parse, limit=None):
        path = db.execute("PRAGMA database_list").fetchone()[2]
        if path:
            stat = os.stat(path)
            source = (os.path.normcase(path), stat.st_dev, stat.st_ino)
            try:
                wal = os.stat(path + "-wal")
                wal_tag = (wal.st_ino, wal.st_size, wal.st_mtime_ns)
            except FileNotFoundError:
                wal_tag = None
            revision = (stat.st_size, stat.st_mtime_ns, wal_tag, db.total_changes)
        else:
            source = db
            revision = db.total_changes

        def tip():
            row = db.execute(
                "SELECT rollout_ordinal,created_at_ms,item_type,substr(item_json,1,256) "
                "FROM thread_items WHERE thread_id=? ORDER BY rollout_ordinal DESC LIMIT 1",
                (sid,)).fetchone()
            return tuple(row) if row else None

        def witness(cursor):
            # Detect a removed/renumbered prefix and replaced boundary. Never
            # select a full image payload when checking a checkpoint.
            n = db.execute("SELECT count(*) FROM thread_items WHERE thread_id=? "
                           "AND rollout_ordinal<?", (sid, cursor)).fetchone()[0]
            rows = db.execute(
                "SELECT rollout_ordinal,created_at_ms,item_type,substr(item_json,1,256) "
                "FROM thread_items WHERE thread_id=? AND rollout_ordinal<=? "
                "ORDER BY rollout_ordinal DESC LIMIT 2", (sid, cursor)).fetchall()
            if not rows or rows[0][0] != cursor or (len(rows) > 1 and rows[1][0] == cursor):
                return None
            return n, tuple(tuple(r) for r in rows)

        return self.read(("sql", source, sid, mode), revision, tip, witness, parse, limit)

    def rollout(self, path, sid, parse, limit=None):
        stat = os.stat(path)

        def witness(cursor):
            offset, _ = cursor
            with open(path, "rb") as stream:
                if os.fstat(stream.fileno()).st_size <= offset:
                    return None
                head = stream.read(min(offset, 1024))
                stream.seek(max(0, offset - 1024))
                return head, stream.read(min(offset, 1024))

        return self.read(("jsonl", path, stat.st_dev, stat.st_ino, sid), stat.st_mtime_ns,
                         lambda: stat.st_size, witness, parse, limit)
