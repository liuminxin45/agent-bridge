"""Synthetic Easel layouts only. No real hosts, credentials or workspaces."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bridge.evidence import lookup


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = root
        self.games = root / "data/games"
        self.games.mkdir(parents=True)
        self.source = root / "sources"
        self.project = self.source / "games/a"
        self.project.mkdir(parents=True)
        (self.source / "games/b").mkdir()
        (self.games / "settings.json").write_text(json.dumps({"sourceRoot": str(self.source)}))
        self.manifest = self.source / "projects.json"
        self.manifest.write_text(json.dumps({"projects": [{"id": p, "engine": "web"} for p in "ab"]}))
        self.enterContext(patch.dict(os.environ, {"AGENT_BRIDGE_EASEL_ROOT": str(root)}))
        os.environ.pop("EASEL_GAMES_SOURCE_ROOT", None)
        self.path = self.games / "runs.sqlite"
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))
        self.db.execute("""CREATE TABLE game_runs(
            id TEXT PRIMARY KEY, project_id, action, status, updated_at, source_digest, message, artifact)""")

    def add(self, ident="a", project="a", status="completed", action="web", link=None):
        rid = ident * 32
        index = self.games / "runs" / rid / "play/index.html"
        index.parent.mkdir(parents=True)
        index.write_text("fixture")
        artifact = {"kind": "web-zip", "playUrl": link or f"/api/games/runs/{rid}/play/"}
        with self.db:
            self.db.execute("INSERT INTO game_runs VALUES(?,?,?,?,?,?,?,?)",
                            (rid, project, action, status, f"2026-01-0{int(ident,16)-9}T10:00:00+00:00",
                             "7"*64, "超时 private-token", json.dumps(artifact)))
        return rid

    def test_explicit_id_is_bound_to_workspace_and_latest_skips_running(self):
        first = self.add()
        second = self.add("b", status="failed")
        self.add("c", status="running")
        foreign = self.add("d", project="b")
        self.assertFalse(lookup(str(self.project), foreign)["connected"])
        self.assertFalse(lookup(str(self.project), "c"*32)["connected"])
        result = lookup(str(self.project), "")
        self.assertEqual(result["runId"], second)
        self.assertEqual(result["status"], "failed")
        self.assertIn("超时", result["summary"])
        self.assertNotIn("private", str(result))
        self.assertFalse(result["playUrl"])
        self.assertEqual(lookup(str(self.source), "")["runId"], foreign)
        receipt = lookup(str(self.project), first)
        self.assertEqual(receipt["version"], "7"*12)
        self.assertEqual(receipt["playUrl"], f"/api/games/runs/{first}/play/")
        self.assertEqual(receipt["projectId"], "a")
        self.assertNotIn("Maker", str(receipt))

    def test_untrusted_or_missing_play_target(self):
        for i, link in zip("ab", ("https://example.test/", "/api/games/runs/other/play/")):
            self.assertFalse(lookup(str(self.project), self.add(i, link=link))["connected"])
        rid = self.add("c")
        (self.games / "runs" / rid / "play/index.html").unlink()
        self.assertFalse(lookup(str(self.project), rid)["connected"])
        check = lookup(str(self.project), self.add("d", action="check"))
        self.assertTrue(check["connected"])
        self.assertFalse(check["playUrl"])

    def test_unregistered_paths_duplicate_registry_and_invalid_ids(self):
        rid = self.add()
        for workspace in (self.root, self.games, self.source / "games", self.project / "../a"):
            self.assertFalse(lookup(str(workspace), rid)["connected"])
        for bad in (None, "a", "../", "' OR 1=1", "x"*32):
            self.assertFalse(lookup(str(self.project), bad)["connected"])
        self.manifest.write_text(json.dumps([{"id":"a","engine":"web"}]*2))
        self.assertFalse(lookup(str(self.project), rid)["connected"])
        self.manifest.write_text('{"projects":[{"id":"a","path":"../games","engine":"web"}]}')
        self.assertFalse(lookup(str(self.project), rid)["connected"])

    def test_no_writes_missing_db_and_active_wal(self):
        self.assertFalse(lookup(str(self.project), "radar")["connected"])
        self.assertFalse((self.root / "data/desk.sqlite").exists())
        self.db.execute("PRAGMA journal_mode=WAL")
        rid = self.add()
        before = {p.name: p.read_bytes() for p in self.games.glob("*.sqlite*") if not p.name.endswith("-shm")}
        self.assertTrue(lookup(str(self.project), rid)["connected"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.games.glob("*.sqlite*")
                                  if not p.name.endswith("-shm")})

    def test_radar_uses_scheduled_receipt_once(self):
        with closing(sqlite3.connect(self.root / "data/desk.sqlite")) as db, db:
            db.executescript("""
                CREATE TABLE collection_runs(id, trigger, scope);
                CREATE TABLE collection_run_tasks(run_id, task_id);
                CREATE TABLE collection_slots(source_id, scheduled_for, task_id);
                CREATE TABLE misc(document TEXT);
                CREATE INDEX unrelated ON misc(json_extract(document,'$.id'));
                CREATE TABLE collection_tasks(id, source_id, status, finished_at, inserted, selected, duplicates);
                INSERT INTO collection_slots VALUES('game-opportunities', '1', 't1'), ('game-opportunities','2','t1');
                INSERT INTO collection_runs VALUES('run-1','scheduled','game-opportunities'),
                    ('run-2','manual','game-opportunities'), ('run-3','scheduled','other');
                INSERT INTO collection_run_tasks VALUES('run-1','t1'), ('run-2','t2'), ('run-3','t3');
                INSERT INTO collection_tasks VALUES
                    ('t1','game-opportunities','partial','2026-01-01T10:00:00+08:00',2,3,8),
                    ('t2','game-opportunities','completed','2026-01-02T10:00:00+08:00',10,10,8),
                    ('t3','other','completed','2026-01-03T10:00:00+08:00',10,10,8);
            """)
        item = lookup(str(self.source), "radar")
        self.assertEqual(item, lookup(str(self.project), "radar"))
        self.assertEqual(item["runId"], "run-1")
        self.assertEqual(item["status"], "partial")
        self.assertEqual((item["inserted"], item["updated"], item["duplicates"]), (2, 1, 8))
        self.assertFalse(lookup(str(self.root), "radar")["connected"])
