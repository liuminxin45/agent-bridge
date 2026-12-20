"""One explicit callback test must not notify wildcard subscribers."""
import tempfile
import unittest
from unittest.mock import patch

from bridge.events import EventBus


class WebhookDeliveryTest(unittest.TestCase):
    def test_explicit_test_delivers_only_to_selected_hook(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(EventBus, "_start_workers"):
            bus = EventBus(tmp)
            first = bus.create_webhook({"url": "https://first.test/a"})["webhook"]
            bus.create_webhook({"url": "https://second.test/b"})
            with patch.object(bus, "_deliver_once", return_value={"ok":True,"status":200}) as send:
                result = bus.test_webhook(first["id"])
                self.assertTrue(result["ok"])
                send.assert_called_once()
                self.assertEqual(send.call_args.args[0]["id"],first["id"])
                self.assertTrue(bus._delivery_q.empty())
                self.assertEqual(bus.list_events()["events"][0]["type"],"webhook.test")
                bus.emit("session.turn.completed")
                self.assertEqual(bus._delivery_q.qsize(),2)
