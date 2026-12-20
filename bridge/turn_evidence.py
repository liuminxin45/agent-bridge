"""Read-only Git samples for managed turn boundaries. Never infer file authorship."""
import json
import os
import queue
import re
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from pathlib import Path

_PHASE = {"session.turn.started":"started", "session.turn.completed":"completed",
          "session.turn.failed":"failed", "session.turn.interrupted":"interrupted"}


def sample(workspace):
    if not workspace or workspace.startswith(("\\\\", "//")) or not os.path.isdir(workspace):
        return {}
    def git(*args):
        p = subprocess.run(["git","--no-optional-locks","-c","core.fsmonitor=false","-C",workspace,*args],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=2, check=True, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        return p.stdout.decode("utf-8","replace")
    revision = git("rev-parse","--verify","HEAD").strip()
    if not re.fullmatch("[a-f0-9]{40,64}",revision):
        return {}
    paths = git("diff","--no-ext-diff","--no-textconv","--relative","--name-only","-z","HEAD","--",".").split("\0")
    files = [v for v in paths if v and not re.search(
        r"(?i)(?:^|/)(?:\.env|\.ssh|\.git|.*(?:password|credential|secret|private.?key)|.*\.(pem|pfx|key))",v)]
    return {"commit":revision, "files":files[:100], "more":len(files)>100}


class TurnEvidence:
    def __init__(self,folder,resolve):
        self.file = Path(folder)/"turn_evidence.sqlite"
        self.resolve = resolve
        self.q = queue.Queue(maxsize=48)
        self.lock = threading.Lock()
        self.worker = None

    def event(self, event, data):
        agent, sid = data.get("agent"), data.get("sessionId")
        if event not in _PHASE or agent not in ("agy","codex") or not sid:
            return
        entry = (agent,sid,int(time.time()*1000),_PHASE[event],str(data.get("turnId") or "")[:160])
        with self.lock:
            if self.q.full():
                return
            self.q.put_nowait(entry)
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._drain,daemon=True, name="turn-evidence")
                self.worker.start()

    def _drain(self):
        while True:
            with self.lock:
                if self.q.empty():
                    self.worker = None
                    return
                item = self.q.get_nowait()
            try:
                self.record(item)
            except Exception:
                # Missing Git, unavailable workspaces and timeouts must never block delivery.
                continue

    def record(self,item):
        agent,sid,stamp,phase,turn_id = item
        if abs(time.time()*1000-stamp)>5000:
            return
        snap = sample(self.resolve(agent,sid))
        if not snap:
            return
        self.file.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.file,timeout=1)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS samples (
                agent TEXT,sid TEXT,stamp INTEGER,phase TEXT,turn_id TEXT,details TEXT,
                PRIMARY KEY (agent,sid,stamp,phase))""")
            db.execute("INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?,?)",
                       (*item,json.dumps(snap,ensure_ascii=False)))

    def lookup(self,agent,sid,stamp,turn_id=""):
        if not self.file.exists() or not stamp:
            return {}
        with closing(sqlite3.connect(self.file.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            first = db.execute("""SELECT stamp,turn_id,details FROM samples
                WHERE agent=? AND sid=? AND phase='started' AND stamp<=?
                ORDER BY stamp DESC LIMIT 1""",(agent,sid,int(stamp))).fetchone()
            if not first or (turn_id and first[1] and turn_id!=first[1]):
                return {}
            last = db.execute("""SELECT stamp,phase,details FROM samples
                WHERE agent=? AND sid=? AND stamp>? ORDER BY stamp LIMIT 1""",(agent,sid,first[0])).fetchone()
            if not last or last[1]=="started" or stamp>last[0]+1500:
                return {}
            return {"before":json.loads(first[2]),"after":json.loads(last[2]),"status":last[1],
                    "started":first[0],"finished":last[0],"matched":bool(turn_id and turn_id==first[1])}
