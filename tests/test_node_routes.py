"""No real nodes or configuration files are needed."""
import http.client
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from bridge import http_pool, web_proxy
from bridge.node_routes import NodeRoutes, cache_key


class TestNodeRoutes(unittest.TestCase):
    def setUp(self):
        self.primary = "https://desktop.invalid"
        self.other = "https://office.invalid"
        self.node = {"id": "desktop", "url": self.primary, "instanceId": "desktop-0001",
                     "candidates": [self.other]}
        self.identities = {self.primary: "different-0002", self.other: "desktop-0001"}
        self.clock = 0
        self.probes = []
        self.routes = NodeRoutes(self.request, lambda url: "localhost" in url, lambda: self.clock)

    def request(self, url, timeout):
        self.assertTrue(url.endswith("/api/node/identity"))
        origin = url[:-len("/api/node/identity")]
        self.probes.append(origin)
        value = self.identities[origin]
        if value is None:
            raise TimeoutError()
        return 200, json.dumps({"ok": True, "bridge": "agent-bridge", "instanceId": value}).encode(), ""

    def test_no_opt_in_no_probes(self):
        node = {"id": "legacy", "url": "http://old.invalid"}
        self.assertIs(self.routes.resolve(node, "POST"), node)
        self.assertEqual(cache_key(node), "legacy")
        self.assertFalse(self.probes)

    def test_wrong_host_never_selected_and_cooldown(self):
        self.assertEqual(self.routes.resolve(self.node)["url"], self.other)
        self.assertEqual(self.probes, [self.primary, self.other])
        self.identities[self.primary] = "desktop-0001"
        self.clock = 3
        self.assertEqual(self.routes.resolve(self.node)["url"], self.other)
        self.assertEqual(len(self.probes), 2)
        self.clock = 10
        self.assertEqual(self.routes.resolve(self.node)["url"], self.other)
        self.assertEqual(self.probes[2:], [self.other])
        self.clock = 46
        self.assertEqual(self.routes.resolve(self.node)["url"], self.primary)
        self.assertEqual(self.probes[3:], [self.primary])

    def test_write_rechecks_identity_even_inside_read_ttl(self):
        self.routes.resolve(self.node)
        self.identities[self.other] = "different-0002"
        with self.assertRaises(ConnectionError):
            self.routes.resolve(self.node, "POST")
        with self.assertRaises(ConnectionError):
            self.routes.resolve(self.node)
        self.assertEqual(self.probes, [self.primary, self.other, self.other])
        self.assertNotEqual(cache_key(self.node), cache_key(dict(self.node, instanceId="replacement-0001")))

    def test_malformed_opt_in_fails_closed(self):
        for extra in ({"instanceId": ""}, {"instanceId": "bad id#"},
                      {"candidates": "http://site.invalid"}, {"candidates": ["https://localhost"]},
                      {"candidates": ["https://u:p@site.invalid"]}, {"url": "file:///folder"},
                      {"url": "https://site.invalid/next"}, {"url": "https://site.invalid/?url=wrong"}):
            with self.assertRaises(ValueError):
                self.routes.resolve(dict(self.node, **extra), "POST")
        self.assertFalse(self.probes)

    def test_writes_are_never_resent_after_remote_disconnect(self):
        for method in ("POST", "PATCH", "DELETE", "PUT"):
            err = http.client.RemoteDisconnected()
            err._ab_was_reused = True
            with patch.object(http_pool, "_single_attempt", side_effect=err) as call:
                with self.assertRaises(http.client.RemoteDisconnected):
                    http_pool.pool_request("https://site.invalid/test", method, b"")
                self.assertEqual(call.call_count, 1)
            pool, conn = Mock(), Mock()
            pool.acquire.return_value = conn, True
            conn.getresponse.side_effect = err
            with patch.object(web_proxy, "_get_upstream_pool", return_value=pool):
                with self.assertRaises(http.client.RemoteDisconnected):
                    web_proxy._upstream_open("https", "site.invalid", "/", method, {}, b"", None, False, 1)
                self.assertEqual(conn.request.call_count, 1)

    def test_loopback_gateway_rejects_wrong_instance_before_handler(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="bridge-route-"))
        path = Path(directory) / "agy_bridge.py"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "agy_bridge.py", path)
        spec = importlib.util.spec_from_file_location("bridge_routes_under_test", path)
        bridge = importlib.util.module_from_spec(spec)
        popen = subprocess.Popen.__init__
        try:
            spec.loader.exec_module(bridge)
        finally:
            subprocess.Popen.__init__ = popen
        writes = []

        class Receiver(bridge.Handler):
            def do_POST(self):
                writes.append(self.rfile.read(int(self.headers["Content-Length"])))
                self._json({"ok": True})

        server = bridge.ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        with patch.object(bridge, "_load_cfg", return_value={"instanceId": "desktop-0001"}):
            self.assertEqual(bridge._http(url + "/demo", "POST", b"wrong", expected="other-0001")[0], 409)
            self.assertFalse(writes)
            node = dict(self.node, url=url, candidates=[])
            selected = bridge._node_routes.resolve(node, "POST")
            self.assertEqual(bridge._http(selected["url"] + "/demo", "POST", b"once",
                                          expected=selected["instanceId"])[0], 200)
            self.assertEqual(writes, [b"once"])
