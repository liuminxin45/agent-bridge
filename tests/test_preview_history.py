import base64
import json
import tempfile
import unittest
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
