import time
import unittest
from unittest.mock import patch
from bridge import remote_workbench as workbench


class RemoteWorkbenchTests(unittest.TestCase):
    def test_only_active_transport(self):
        routes = workbench.active_routes("""
100.78.0.1 a u windows active; direct 192.168.10.2:41641, tx 2 rx 2
100.78.0.2 b u linux active; relay "abc", tx 222 rx 333
100.78.0.3 c u linux idle; relay "abc"
100.78.0.4 d u windows active; peer-relay sample, tx 3 rx 4
100.78.0.5 e u ios offline
""")
        self.assertEqual(routes, {"100.78.0.1": "direct", "100.78.0.2": "relay", "100.78.0.4": "relay"})

    def test_desktop_local_identity_only(self):
        dns = "work.tail123.ts.net."
        url = "https://work.tail123.ts.net:7443"
        self.assertEqual(workbench.desktop_url(url + "/", dns), url)
        for other in [url + "/?x=1", url + "/#token", url.replace("work","x"), url.replace("https","http"),
                      url.replace("7443","8765"), url.replace("work","a@work"), "file:///not-a-host"]:
            self.assertFalse(workbench.desktop_url(other,dns))

    def test_never_send_peer_list_or_stale_evidence(self):
        nodes = [{"id":"office", "url":"http://100.64.0.3:8765"}]
        snap = dict(routes={"100.64.0.1":"direct","100.64.0.2":"direct","100.64.0.3":"relay"},
                    sampled=1, checked=time.monotonic(), address="100.64.0.12")
        with patch.object(workbench, "_sample", snap), patch.object(workbench, "_busy", True):
            result = workbench.describe("100.64.0.1", nodes, 8765)
            self.assertEqual(result["entryPath"], "direct")
            self.assertEqual(result["targets"]["office"], "relay")
            self.assertNotIn("100.64.0.2", str(result))
            self.assertEqual(result["mobile"], "http://100.64.0.12:8765/")
            snap["checked"] -= 60
            result = workbench.describe("100.64.0.1", nodes, 8765)
            self.assertEqual(result["entryPath"], "unknown")
            self.assertEqual(result["targets"]["office"], "unknown")
