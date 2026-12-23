"""PHD Dot source isolation. No installed agent or live data required."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import agy_bridge as bridge


class DotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        home = patch.multiple(bridge, DOT_HOME=tmp.name, DOT_PINS_PATH=str(self.root / "pins.json"), CODEX_STATE=str(self.root / "absent"),
                              _COLLECT_CACHE={"val": None})
        home.start()
        self.addCleanup(home.stop)
        rollout = self.root / "rollout.jsonl"
        rollout.write_text(json.dumps(dict(type="response_item", payload=dict(
            type="message", role="assistant", content=[dict(type="output_text", text="fallback")]))) + "\n")
        with closing(sqlite3.connect(self.root / "state_5.sqlite")) as db:
            db.execute("create table threads(id,title,cwd,model,archived,updated_at_ms,rollout_path,source)")
            for tid, archived, source in [("a", 0, "vscode"), ("b", 1, "vscode"), ("c", 0, "subagent")]:
                db.execute("insert into threads values(?, 'Dot', '', '', ?, 0, ?, ?)",
                           (tid, archived, str(rollout), source))
            db.commit()

    def test_dot_only_archive_and_fallback(self):
        self.assertEqual([r["id"] for r in bridge.codex_collect()], ["phd-a"])
        self.assertEqual([r["id"] for r in bridge.codex_collect(False, True)], ["phd-b"])
        self.assertEqual(bridge.codex_transcript("phd-a", 10)["messages"][0]["text"], "fallback")
        self.assertFalse((self.root / "thread_history_1.sqlite").exists())
        with self.assertRaises(ValueError):
            bridge.codex_transcript("phd-c", 10)

    def test_duplicate_id_and_paging(self):
        with patch.object(bridge, "_dot_only", return_value=False), patch.object(
                bridge, "_codex_collect", return_value=[{"id": "a"}]):
            self.assertEqual([r["id"] for r in bridge.codex_collect()], ["a", "phd-a"])
        with closing(sqlite3.connect(self.root / "thread_history_1.sqlite")) as db:
            db.execute("create table thread_items(thread_id,rollout_ordinal,item_type,item_json,created_at_ms)")
            for i in range(5):
                db.execute("insert into thread_items values('a',?,'userMessage',?,?)",
                           (i, json.dumps(dict(content=[dict(type="text", text=f"hello {i}")])), i))
            db.commit()
        with patch.object(bridge, "_codex_prefs_get", side_effect=AssertionError):
            page = bridge._history_page("codex", "phd-a", {"before_idx": ["4"]}, 2)
        self.assertEqual([m["text"] for m in page["messages"]], ["hello 2", "hello 3"])
        self.assertEqual(page["totalCount"], 5)

    def test_turn_lifecycle(self):
        path = self.root / "rollout.jsonl"
        with patch.object(bridge, "_codex_writer_lock_held", side_effect=AssertionError):
            for event, running in [("task_started", True), ("task_complete", False)]:
                path.write_text(json.dumps(dict(type="event_msg", payload=dict(type=event, turn_id="t"))) + "\n")
                self.assertEqual(bridge._codex_desktop_run_state("phd-a"), running)

    def test_local_pin(self):
        with patch.object(bridge, "_codex_update_global_pins", side_effect=AssertionError):
            for pinned in (True, True, False):
                bridge.codex_pin("phd-a", pinned)
                self.assertEqual(bridge.codex_collect()[0]["pinned"], pinned)
                self.assertEqual(bridge._dot_pins(), ["phd-a"] if pinned else [])

    def test_no_codex_control(self):
        with self.assertRaises(ValueError):
            bridge.codex_send("phd-a", "test")
        with self.assertRaises(ValueError):
            bridge.codex_stop("phd-a")
        with self.assertRaises(ValueError):
            bridge._codex_start_app_server_turn("phd-a", "", [], {})


if __name__ == "__main__":
    unittest.main()
