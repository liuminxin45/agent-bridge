import base64
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from bridge.preview_history import lookup, key, MAGIC


class PreviewHistory(unittest.TestCase):
    def test_only_unambiguous_same_thread_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "history.jsonl"
            target = key("C:/project/a.png")
            call = dict(type="custom_tool_call", call_id="1")
            view = dict(type="item_completed", thread_id="abc",
                        item=dict(type="ImageView", path="file:///C:/project/a.png"))
            image = dict(type="input_image", image_url="data:image/png;base64," +
                         base64.b64encode(MAGIC["png"]).decode())
            reply = dict(type="custom_tool_call_output", call_id="1", output=[image])

            def check(i, output, expected=None, thread="abc", path=target):
                records = [dict(type="event_msg" if v is view else "response_item", payload=v)
                           for v in (call, view, output)]
                p.write_text("\n".join(map(json.dumps, records)), encoding="utf8")
                self.assertEqual(lookup(p, i, thread, path), expected)

            check(1, reply, (MAGIC["png"], "image/png"))
            check(2, reply, thread="def")
            check(3, reply, path=target+"x")
            check(4, dict(reply, call_id="2"))
            check(5, dict(reply, output=[image, image]))
            check(6, dict(reply, output=[dict(image, image_url="data:image/png;base64,SGk=")]))

    def test_export_scope_requires_matching_thread_assistant_and_actual_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            export = root / "exports"
            export.mkdir()
            img = export / "screen 01.png"
            other = export / "unpublished.png"
            outside = root / "outside.png"
            private = export / ".ssh" / "secret.png"
            private.parent.mkdir()
            for f in (img, other, outside, private):
                f.write_bytes(MAGIC["png"] + b"source")
            history = root / "history.jsonl"
            sources = root / "preview-sources.json"
            def message(role, *files):
                text = " ".join(f"![screen]({f.as_uri()})" for f in files)
                return {"type": "response_item", "payload": {"type": "message", "role": role,
                        "content": [{"type": "output_text", "text": text}]}}
            recs = [{"type": "session_meta", "payload": {"id": "tid"}},
                    message("user", other), message("assistant", img, outside, private)]
            history.write_text("\n".join(map(json.dumps, recs)), encoding="utf8")
            def fetch(f, tid="tid"):
                return lookup(history, 1, tid, key(str(f)))
            with patch("bridge.preview_history.SOURCE_FILE", sources):
                self.assertIsNone(fetch(img))
                sources.write_text(json.dumps({"tid": [str(export)], "other": [str(export)]}))
                self.assertEqual(fetch(img), (img.read_bytes(), "image/png"))
                self.assertIsNone(fetch(img, "other"))
                for denied in (other, outside, private):
                    self.assertIsNone(fetch(denied))
                img.write_bytes(b"not an image")
                self.assertIsNone(fetch(img))
                img.unlink()
                self.assertIsNone(fetch(img))
