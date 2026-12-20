"""Thread-safe, turn-scoped human authorization. No real home directory or command execution."""
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from bridge.interactions import (InteractionConflict, PendingInteractionManager, codex_review_details,
                                 codex_review_result)

COMMAND = "item/commandExecution/requestApproval"


class InteractionApprovalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        copied = Path(tmp.name) / "agy_bridge.py"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "agy_bridge.py", copied)
        spec = importlib.util.spec_from_file_location("review_bridge_under_test", copied)
        cls.bridge = importlib.util.module_from_spec(spec)
        popen = subprocess.Popen.__init__
        try:
            spec.loader.exec_module(cls.bridge)
        finally:
            subprocess.Popen.__init__ = popen

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "pending.json"
        self.mgr = PendingInteractionManager(str(self.path))
        self.guard = True

    def request(self, **opts):
        rec, _ = self.mgr.create_live("codex", "thread", "permission", [], turn_id="turn",
                                      review={"canApprove": True, "command": "private-arguments"},
                                      guard=lambda: self.guard, **opts)
        return {**rec, "confirmed": True}

    def test_replay_missing_context_and_double_click(self):
        rec = self.request()
        iid = rec["interactionId"]
        for field in ("version", "sessionId", "turnId", "agent", "confirmed"):
            with self.assertRaises(ValueError):
                self.mgr.respond(iid, action="allow_once", expected={**rec, field: "unknown"})
        with self.assertRaises(ValueError):
            self.mgr.respond(iid, action="approve", expected=rec)
        result = self.mgr.respond(iid, action="allow_once", expected=rec)
        self.assertTrue(result["live_delivered"])
        self.assertFalse(result["fallback_text"])
        with self.assertRaises(InteractionConflict):
            self.mgr.respond(iid, action="reject", expected=rec)
        self.assertEqual(self.mgr.wait_for_response(iid)["action"], "allow_once")

    def test_cancelled_turn_and_expired_turn(self):
        record = self.request()
        self.guard = False
        with self.assertRaises(InteractionConflict):
            self.mgr.respond(record["interactionId"], action="allow_once", expected=record)
        self.guard = True
        record = self.request(timeout_s=0)
        with self.assertRaises(InteractionConflict):
            self.mgr.respond(record["interactionId"], action="allow_once", expected=record)
        self.assertFalse(self.mgr.list_pending())

    def test_independent_waiters_no_sensitive_replay(self):
        first = self.request()
        second = self.request()
        self.mgr.create_live("codex", "other", "question", [])
        self.assertNotIn("private-arguments", self.path.read_text(encoding="utf-8"))
        self.assertNotIn("private-arguments", str(self.mgr.list_pending()))
        self.assertIn("private-arguments", str(self.mgr.list_pending(include_review=True)))
        self.mgr.respond(first["interactionId"], action="reject", expected=first)
        self.assertEqual(self.mgr.wait_for_response(first["interactionId"])["action"], "reject")
        self.assertEqual(self.mgr.list_pending("thread")[0]["interactionId"], second["interactionId"])

    def test_scope_and_missing_capabilities(self):
        self.assertFalse(codex_review_details(COMMAND, {"command":"git", "availableDecisions":["acceptForSession"]})["canApprove"])
        self.assertFalse(codex_review_details("item/fileChange/requestApproval", {"grantRoot":"C:/"})["canApprove"])
        rights = {"permissions": {"network": {"enabled": True}}}
        self.assertEqual(codex_review_result("item/permissions/requestApproval", rights), {"permissions": {}, "scope": "turn"})
        self.assertEqual(codex_review_result("item/permissions/requestApproval", rights, True), {**rights, "scope":"turn"})
        self.assertEqual(codex_review_result(COMMAND, {}), {"decision":"decline"})

    def test_apply_review_policy_explicitly_or_fail_closed(self):
        b = self.bridge
        with patch.object(b, "_codex_writer_lock_held", return_value=False):
            policy = b._codex_review_mode("example")
            self.assertFalse(policy["enabled"])
            change = {"confirmed":True, "enabled":True, "version":policy["version"]}
            self.assertTrue(b._codex_review_mode("example", change)["enabled"])
            with self.assertRaises(InteractionConflict):
                b._codex_review_mode("example", change)
        params = b._codex_access_params(True, turn=True)
        self.assertEqual(params["approvalPolicy"], "on-request")
        self.assertEqual(params["approvalsReviewer"], "user")
        self.assertEqual(params["sandboxPolicy"]["type"], "workspaceWrite")
        b._verify_codex_review({"result": {**params, "sandbox": params["sandboxPolicy"]}})
        with self.assertRaises(ValueError):
            b._verify_codex_review({"result": {**params, "sandbox":{"type":"dangerFullAccess"}}})

    def test_rpc_waits_for_actual_confirmation(self):
        b = self.bridge
        proc = Mock(stdin=io.StringIO())
        proc.poll.return_value = None
        state = {"turn_id":"turn"}
        msg = {"method":COMMAND, "id":4, "params":{"threadId":"thread", "turnId":"turn", "command":"git status"}}
        with (patch.dict(b._codex_active_turns, {"thread":state}), patch.object(b, "_ix_mgr", return_value=self.mgr),
              patch.object(b, "_codex_stream_emit") as emit, patch.object(b, "_emit_bus_event") as bus):
            th = threading.Thread(target=b._codex_wait_approval, args=(proc, threading.Lock(), "thread", state, msg), daemon=True)
            th.start()
            for _ in range(50):
                if self.mgr.list_pending():
                    break
                time.sleep(0.01)
            self.assertEqual(proc.stdin.getvalue(), "")
            rec = self.mgr.list_pending(include_review=True)[0]
            self.mgr.respond(rec["interactionId"], action="allow_once", expected={**rec, "confirmed":True})
            th.join(2)
            self.assertFalse(th.is_alive())
            self.assertEqual(json.loads(proc.stdin.getvalue())["result"]["decision"], "accept")
            self.assertNotIn("git status", str(emit.call_args_list))
            self.assertNotIn("git status", str(bus.call_args_list))
