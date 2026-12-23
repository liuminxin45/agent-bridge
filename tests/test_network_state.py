import unittest
from unittest.mock import Mock, patch

from bridge.net_monitor import NetworkMonitor


class TunnelTests(unittest.TestCase):
    def setUp(self):
        self.log = Mock()
        self.m = NetworkMonitor(self.log, probe_ts_fn=lambda: self.sample,
                                probe_host_fn=lambda: {"online": True})

    def tick(self, state="Running", online=False):
        self.sample = dict(installed=True, backendState=state, online=online)
        self.m.check_once()
        t = self.m.snapshot()["tailscale"]
        return t["status"], t["online"]

    def test_transient_and_recovery(self):
        self.assertEqual(self.tick(online=True), ("online", True))
        for _ in range(4):
            self.assertEqual(self.tick("cli_timeout"), ("timeout", None))
        self.assertEqual(self.tick(), ("reconnecting", None))
        self.assertEqual(self.tick("parse_error"), ("unknown", None))
        self.assertEqual(self.tick(), ("reconnecting", None))
        self.assertEqual(self.tick(), ("reconnecting", None))
        self.assertEqual(self.tick(online=True), ("online", True))
        self.assertNotIn("network.tailscale_offline", str(self.log.mock_calls))

    def test_confirmed_and_stale(self):
        self.tick(online=True)
        self.tick()
        self.tick()
        self.assertEqual(self.tick(), ("offline", False))
        self.assertIn("network.tailscale_offline", str(self.log.mock_calls))
        self.tick(online=True)
        with patch("bridge.net_monitor.time.time", return_value=10**10):
            self.assertEqual(self.m.snapshot()["tailscale"]["status"], "timeout")
        self.assertEqual(self.tick("Stopped"), ("offline", False))
