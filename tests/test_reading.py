"""Read views use synthetic sources; no access to personal chat logs."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from bridge.reading import Reading

class ReadingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.catalog = [dict(id="sid", title="游戏节奏", project="小游戏", lastMsgTs=5000)]
        self.messages = [
            dict(role="user", text="保留原音效", idx=0, ts=100),
            dict(role="model", text="处理 E_TIMEOUT", idx=1, ts=200),
            dict(role="user", text="新图", idx=2, ts=300, attachments=[dict(name="Photo.png")]),
            dict(role="user", text="password=do-not-search", idx=3, ts=400),
            dict(role="system", text="do-not-search", idx=4, ts=450)]
        self.reading = Reading(tmp.name, lambda agent:self.catalog,
                               lambda agent,sid:self.messages,
                               lambda req:dict(id="draft",workspace="repo",base="head"),
                               lambda sid:"actual" if sid=="draft" else sid)
        self.profile = "1"*64

    def test_scoped_search_indexes_without_returning_other_sessions(self):
        self.catalog.append(dict(id="second", title="同项目", project="小游戏", lastMsgTs=4000))
        self.assertEqual([x['sid'] for x in self.send('search', q='保留', sid='second')['items']], ['second'])
        self.assertEqual(len(self.send('search', q='保留')['items']), 2)
        self.assertEqual(self.send('search', q='保留', sid='not-found')['items'], [])

    def send(self, op, **kw):
        return self.reading.request(dict(profile=self.profile,agent="codex",op=op,**kw))

    def test_search_scope(self):
        for q,idx in [("音效",0),("e_timeout",1),("photo.p",2)]:
            self.assertEqual(self.send("search",q=q)["items"][0]["idx"],idx)
        self.assertEqual(len(self.send("search",outline="sid")["items"]),2)
        self.assertFalse(self.send("search",q="do-not-search")["items"])
        self.assertFalse(self.send("search",q="音效",project="其他")["items"])
        self.assertFalse(self.send("search",q="音效",role="model")["items"])
        self.catalog.clear()
        self.assertFalse(self.send("search",q="音效")["items"])
        with self.reading.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0],0)

    def test_pair_and_progress(self):
        j = self.send("mark",kind="read",sid="sid",data=dict(seen=50,idx=1))
        other = "2"*64
        self.assertFalse(self.reading.request(dict(profile=other,op="list"))["records"])
        code = self.send("pair")["code"]
        self.assertEqual(self.reading.request(dict(profile=other,op="join",code=code))["profile"],self.profile)
        with self.assertRaises(ValueError):
            self.send("join",code=code)
        updated=self.send("mark",kind="read",sid="sid",data=dict(seen=10,idx=0),expected=j["record"]["rev"])
        self.assertEqual(updated["record"]["data"],dict(seen=50,idx=0))
        with self.assertRaises(ValueError):
            self.send("mark",kind="read",sid="sid",data=dict(seen=123,idx=1),expected=j["record"]["rev"])

    def test_concurrent_decisions(self):
        def change(action):
            try:
                self.send("mark",kind="review",ref="v1",sid="sid",data={"action":action})
                return 1
            except ValueError:
                return 0
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(change,["pass","revise"])),1)
        self.send("mark",kind="review",ref="v2",sid="sid",data={"action":"pending"})
        self.assertEqual(len(self.send("list")["records"]),2)

    def test_child_alias_and_depth(self):
        args=dict(childAgent="codex",action="review",idx=0,ref="0.test")
        self.send("fork",sid="sid",**args)
        row=self.send("list")["records"][0]
        self.assertEqual(row["data"]["childId"],"actual")
        with self.assertRaises(ValueError):
            self.send("fork",sid="actual",**args)


    def test_one_receipt_can_only_bind_once(self):
        record=dict(runId="run-1",kind="radar",status="completed",version="",summary="已更新")
        req=dict(profile=self.profile,agent="codex",idx=0,sid="first")
        self.reading.bind(req,record)
        self.assertEqual(self.reading.bind({**req,"sid":"second"},record)["linked"]["sid"],"first")
        self.assertEqual(len(self.send("list")["records"]),1)

    def test_fts_update_removes_superseded_content(self):
        self.assertEqual(self.send("search",q="e_timeout")["items"][0]["idx"],1)
        self.catalog[0]["lastMsgTs"]+=1
        self.messages[1]["text"]="新版本已生效"
        self.assertFalse(self.send("search",q="e_timeout")["items"])
        self.assertTrue(self.send("search",q="新版本已")["items"])

    def test_turn_evidence_requires_both_boundaries(self):
        from bridge.turn_evidence import TurnEvidence
        from unittest.mock import patch
        import time
        ts=int(time.time()*1000)
        store=TurnEvidence(self.reading.file.parent,lambda a,s:"test")
        with patch("bridge.turn_evidence.sample",return_value={"commit":"a"*40,"files":[]}):
            store.record(("codex","A",ts,"started","one"))
            self.assertFalse(store.lookup("codex","A",ts+20))
            store.record(("codex","A",ts+50,"completed","one"))
            self.assertTrue(store.lookup("codex","A",ts+20,"one")["matched"])
            self.assertFalse(store.lookup("codex","A",ts+20,"two"))
            self.assertFalse(store.lookup("codex","A",ts+2000))
            self.assertFalse(store.lookup("codex","B",ts+20))
