"""Private reading positions, review decisions and a disposable, node-local message index."""
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

AGENTS = ("agy", "codex", "workbuddy")
KEY = re.compile(r"[\w.:@-]{1,256}")
SECRET = re.compile(r"(?i)(?:-----BEGIN [\w ]*PRIVATE KEY|(?:api[_-]?key|authorization|access[_-]?token|password)\s*[:=]|\b(?:sk-|ghp_|github_pat_)[\w-]{16,})")


def _id(value):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise ValueError("无效的记录标识")
    return value


def _profile(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("浏览器阅读标识无效")
    return hashlib.sha256(value.encode()).hexdigest()


def _fields(m):
    if m.get("role") not in ("user", "model", "assistant") or m.get("type") in ("notice", "interaction", "system"):
        return "", ""
    text = str(m.get("text") or m.get("content") or "")
    text = re.sub(r"<referenced_context>.*?</referenced_context>", "", text, flags=re.S)
    names = " ".join(str(a.get("name") or a.get("fileName") or "").replace("\\", "/").split("/")[-1]
                     for a in (m.get("attachments") or []) if isinstance(a, dict))
    if SECRET.search(text + names) or text.startswith(("<environment_context>", "# AGENTS.md instructions")):
        return "", ""
    return text.strip(), names


class Reading:
    def __init__(self, folder, catalog, history, create=None, resolve=None):
        self.create = create
        self.resolve = resolve or (lambda v: v)
        self.fork_lock = threading.Lock()
        self.file = Path(folder) / "reading.sqlite3"
        self.catalog, self.history = catalog, history
        self.lock = threading.Lock()
        self.index_lock = threading.Lock()
        self.codes = {}
        self.ready = False
        self.has_fts = False

    @contextmanager
    def db(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.file, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            with self.lock:
                if not self.ready:
                    conn.executescript("""
                    PRAGMA journal_mode=WAL;
                    CREATE TABLE IF NOT EXISTS marks (
                      owner TEXT, agent TEXT, sid TEXT, kind TEXT, ref TEXT, data TEXT, rev INTEGER,
                      PRIMARY KEY(owner,agent,sid,kind,ref));
                    CREATE TABLE IF NOT EXISTS indexed (agent TEXT,sid TEXT,stamp TEXT,PRIMARY KEY(agent,sid));
                    CREATE TABLE IF NOT EXISTS messages (
                      agent TEXT,sid TEXT,idx INTEGER,stamp INTEGER,role TEXT,body TEXT,files TEXT,needle TEXT,
                      PRIMARY KEY(agent,sid,idx));
                    CREATE INDEX IF NOT EXISTS newest ON messages(agent,stamp DESC);
                    """)
                    if conn.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0] and sqlite3.sqlite_version_info >= (3,34):
                        fresh = not conn.execute("SELECT 1 FROM sqlite_master WHERE name='search_fts'").fetchone()
                        conn.executescript("""
                        CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
                          needle,content='messages',content_rowid='rowid',tokenize='trigram');
                        CREATE TRIGGER IF NOT EXISTS search_insert AFTER INSERT ON messages BEGIN
                          INSERT INTO search_fts(rowid,needle) VALUES(new.rowid,new.needle);
                        END;
                        CREATE TRIGGER IF NOT EXISTS search_delete AFTER DELETE ON messages BEGIN
                          INSERT INTO search_fts(search_fts,rowid,needle) VALUES('delete',old.rowid,old.needle);
                        END;
                        """)
                        if fresh:
                            conn.execute("INSERT INTO search_fts(search_fts) VALUES('rebuild')")
                            conn.commit()
                        self.has_fts = True
                    self.ready = True
            with conn:
                yield conn
        finally:
            conn.close()

    def request(self, req):
        op = req.get("op")
        if op == "search":
            return self.search(req)
        owner = _profile(req.get("profile"))
        if op in ("pair", "join"):
            with self.lock:
                now = time.monotonic()
                self.codes = {k: v for k, v in self.codes.items() if v[0] > now}
                if op == "pair":
                    if len(self.codes) >= 128:
                        raise ValueError("请稍后重试配对")
                    code = secrets.token_hex(8)
                    self.codes[code] = (now + 120, req["profile"])
                    return {"code": code}
                item = self.codes.pop(str(req.get("code", "")).strip().lower(), None)
                if not item:
                    raise ValueError("同步码无效或已过期")
                return {"profile": item[1]}
        if op == "fork":
            return self.fork(req, owner)
        with self.db() as db:
            if op == "list":
                return {"records": [dict(r) | {"data": self._data(r)} for r in db.execute(
                    "SELECT agent,sid,kind,ref,data,rev FROM marks WHERE owner=? ORDER BY rev DESC", (owner,))]}
            agent = req.get("agent")
            sid = _id(req.get("sid"))
            kind = req.get("kind")
            if op != "mark" or agent not in AGENTS or kind not in ("read", "save", "child", "branch", "review", "group"):
                raise ValueError("不支持的阅读操作")
            ref = _id(req.get("ref", "latest"))
            key = (owner, agent, sid, kind, ref)
            value = req.get("data")
            if not isinstance(value, dict) or len(json.dumps(value, ensure_ascii=False)) > 1200:
                raise ValueError("无效的阅读记录")
            clean = {}
            for k in ("idx", "offset", "ts", "seen", "length"):
                if k in value:
                    clean[k] = int(value[k])
            for k in ("label", "action", "childId", "childAgent", "workspace", "message", "source"):
                if k in value:
                    clean[k] = str(value[k])[:240]
            if kind == "save" and SECRET.search(clean.get("label","")):
                clean["label"] = "已收藏的消息"
            if kind == "review" and clean.get("action") not in ("pass", "revise", "pending"):
                raise ValueError("验收决定无效")
            if kind in ("child", "branch"):
                _id(clean.get("childId"))
                if clean.get("childAgent") not in AGENTS:
                    raise ValueError("请核对目标 Agent")
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT data,rev FROM marks WHERE owner=? AND agent=? AND sid=? AND kind=? AND ref=?", key).fetchone()
            ver = old["rev"] if old else 0
            if req.get("expected", 0) != ver:
                raise ValueError("其他设备已更新，请刷新后核对")
            if kind in ("child","branch") and (not old or json.loads(old["data"])["childAgent"] != clean.get("childAgent") or
                     self.resolve(json.loads(old["data"])["childId"]) != clean.get("childId")):
                raise ValueError("请通过会话创建操作记录关联关系")
            if kind == "read" and old:
                clean["seen"] = max(clean.get("seen", 0), json.loads(old["data"]).get("seen", 0))
            rev = max(ver+1, time.time_ns()//1000000)
            if req.get("remove") and kind == "save":
                db.execute("DELETE FROM marks WHERE owner=? AND agent=? AND sid=? AND kind=? AND ref=?", key)
                return {"removed": True}
            db.execute("INSERT OR REPLACE INTO marks VALUES (?,?,?,?,?,?,?)", (*key,json.dumps(clean),rev))
            return {"record":dict(agent=agent,sid=sid,kind=kind,ref=ref,data=clean,rev=rev)}

    def bind(self, req, record):
        owner = _profile(req.get("profile"))
        ref = _id(record["kind"] + "." + record["runId"])
        data = dict(idx=int(req["idx"]),ts=int(req.get("ts") or 0),action=record["status"],
                    source=record["runId"],message=record["version"],label=record["summary"])
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT agent,sid,data FROM marks WHERE owner=? AND kind='external' AND ref=?",
                                  (owner,ref)).fetchone()
            if previous:
                return {"linked":dict(agent=previous["agent"],sid=previous["sid"],data=json.loads(previous["data"]))}
            db.execute("INSERT INTO marks VALUES (?,?,?,?,?,?,?)",
                       (owner,req["agent"],req["sid"],"external",ref,json.dumps(data),time.time_ns()//1000000))
            return {"linked":dict(agent=req["agent"],sid=req["sid"],data=data)}

    def _data(self, record):
        data = json.loads(record["data"])
        if record["kind"] in ("child", "branch"):
            key = data["childId"]
            data["childId"] = self.resolve(key) or key
        return data

    def fork(self, req, owner):
        agent, sid = req.get("agent"), _id(req.get("sid"))
        if agent not in AGENTS or self.create is None:
            raise ValueError("执行端不支持会话协作")
        idx, ts = int(req.get("idx")), int(req.get("ts", 0))
        kind = "branch" if req.get("action") == "branch" else "child"
        ref = _id(req.get("ref")) + "." + secrets.token_hex(6)
        with self.fork_lock, self.db() as db:
            relations = db.execute("SELECT * FROM marks WHERE kind='child'").fetchall()
            if kind == "child":
                for row in relations:
                    d = self._data(row)
                    if d["childAgent"] == agent and d["childId"] == sid:
                        raise ValueError("请从原会话发起协作")
                active = {(a, str(item["id"])) for a in ("codex", "agy")
                          for item in self.catalog(a) if item.get("live") in ("running", "busy", "streaming")}
                if sum((self._data(r)["childAgent"], self._data(r)["childId"]) in active
                       for r in relations if r["agent"] == agent and r["sid"] == sid) >= 3:
                    raise ValueError("已有三条协作会话运行中，请先等待结果")
            target = self.create(req)
            value = {"childId": target["id"], "childAgent": req["childAgent"], "idx":idx, "ts":ts,
                     "workspace":target["workspace"], "source":target["base"], "action":req["action"],
                     "label":"来自第 " + str(idx+1) + " 条消息"}
            db.execute("INSERT INTO marks VALUES (?,?,?,?,?,?,?)",
                       (owner,agent,sid,kind,ref,json.dumps(value),time.time_ns()//1000000))
            return target

    def _index(self, db, agent, catalog):
        versions = dict(db.execute("SELECT sid,stamp FROM indexed WHERE agent=?", (agent,)))
        for sid in versions.keys() - catalog.keys():
            db.execute("DELETE FROM messages WHERE agent=? AND sid=?", (agent,sid))
            db.execute("DELETE FROM indexed WHERE agent=? AND sid=?", (agent,sid))
        db.commit()
        todo = []
        for sid, item in catalog.items():
            stamp = str((item.get("lastMsgTs"), item.get("updatedAt"), item.get("msgCount"), item.get("live")))
            if versions.get(sid) != stamp:
                todo.append((sid, stamp))
        deadline = time.monotonic() + 0.45
        count = 0
        for sid, stamp in todo:
            if count >= 8:
                break
            if time.monotonic() > deadline:
                break
            try:
                messages = self.history(agent, sid)
            except (ValueError, OSError, RuntimeError, sqlite3.Error):
                continue
            if messages is None:
                continue
            db.execute("DELETE FROM messages WHERE agent=? AND sid=?", (agent,sid))
            rows = {}
            for pos, msg in enumerate(messages):
                text, files = _fields(msg)
                if text or files:
                    rows[int(msg.get("idx",pos))] = (agent,sid,int(msg.get("idx",pos)),int(msg.get("ts") or 0),
                                 "user" if msg["role"]=="user" else "model", text, files, (text+"\n"+files).casefold())
            db.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?)", rows.values())
            db.execute("INSERT OR REPLACE INTO indexed VALUES (?,?,?)", (agent,sid,stamp))
            db.commit()
            count += 1
        return len(todo)-count

    def search(self, req):
        agent = req.get("agent")
        query = str(req.get("q", "")).strip().casefold()
        outline = req.get("outline")
        session = str(req.get("sid") or "")
        if agent not in AGENTS or len(query) > 200 or (not query and not outline):
            raise ValueError("请指定会话或搜索内容")
        project = str(req.get("project") or "").casefold()
        catalog = {str(a["id"]): a for a in self.catalog(agent) if a.get("id")}
        if outline and outline not in catalog:
            raise ValueError("会话已移除或已归档")
        with self.db() as db:
            if self.index_lock.acquire(timeout=1):
                try:
                    first = outline or session
                    if first in catalog:
                        catalog = {first:catalog[first], **catalog}
                    remaining = self._index(db, agent, catalog)
                finally:
                    self.index_lock.release()
            else:
                remaining = 1
            clauses = ["agent=?","instr(needle,?)>0"]
            args = [agent,query]
            if session:
                clauses.append("sid=?")
                args.append(session)
            if self.has_fts and len(query)>=3 and "\x00" not in query:
                clauses.append("rowid IN (SELECT rowid FROM search_fts WHERE search_fts MATCH ?)")
                args.append('"'+query.replace('"','""')+'"')
            if outline:
                clauses.extend(["sid=?","role='user'"])
                args.append(outline)
            if req.get("role") in ("user","model"):
                clauses.append("role=?")
                args.append(req["role"])
            elif req.get("role")=="file":
                clauses.append("files<>''")
            if req.get("since"):
                clauses.append("stamp>=?")
                args.append(int(req["since"]))
            limit = 60 if outline else 30
            offset = max(0,int(req.get("offset",0)))
            hits = []
            for row in db.execute("SELECT * FROM messages WHERE "+" AND ".join(clauses)+" ORDER BY stamp DESC,idx DESC",args):
                meta = catalog.get(row["sid"])
                if meta is None or project not in str(meta.get("project") or "").casefold():
                    continue
                if req.get("role")=="file" and query not in row["files"].casefold():
                    continue
                if offset:
                    offset -= 1
                    continue
                text = row["body"] if query in row["body"].casefold() else row["files"]
                p = max(0,text.casefold().find(query)-26)
                hits.append(dict(sid=row["sid"],agent=agent,idx=row["idx"],ts=row["stamp"],role=row["role"],
                                 title=meta.get("title") or meta.get("project") or row["sid"],
                                 snippet=text[p:p+122], files=row["files"][:180]))
                if len(hits)>limit:
                    break
            return {"items":hits[:limit],"more":len(hits)>limit,"remaining":remaining}
