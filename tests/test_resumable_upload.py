"""Exercise the real HTTP upload endpoints in an isolated, restartable Bridge."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import urlencode
import uuid


# Importing agy_bridge installs process-wide logging and patches Popen on Windows.
# Keep both those changes and all upload files in the disposable test process.
SERVER = """
import os, sys, threading
from http.server import ThreadingHTTPServer
sys.path.insert(0, os.getcwd())
for key in ("HOME", "USERPROFILE", "CODEX_HOME", "APPDATA", "LOCALAPPDATA"):
    os.environ[key] = os.getcwd()
from agy_bridge import Handler

with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    print(server.server_port, flush=True)
    sys.stdin.read()
    server.shutdown()
"""


class ResumableUploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1]
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="bridge-upload-")))
        for name in ("agy_bridge.py", "attachments.py", "workspace_fs.py"):
            shutil.copyfile(source / name, cls.root / name)
        shutil.copytree(source / "bridge", cls.root / "bridge", ignore=shutil.ignore_patterns("__pycache__"))
        cls.start_server()
        cls.addClassCleanup(cls.stop_server)

    @classmethod
    def start_server(cls):
        cls.server = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", SERVER], cwd=cls.root,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            cls.port = int(cls.server.stdout.readline())
        except Exception:
            cls.stop_server()
            raise

    @classmethod
    def stop_server(cls):
        cls.server.communicate(timeout=10)

    def setUp(self):
        self.uid = uuid.uuid4().hex
        self.base = "/api"

    def request(self, path, data=None, expected=200, content_type="application/octet-stream"):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request("GET" if data is None else "POST", self.base + path, data,
                         {"Content-Type": content_type, "Connection": "close"})
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, expected, result)
            self.assertEqual(result["ok"], expected == 200, result)
            return result

    def status(self):
        return self.request("/upload-status?uid=" + self.uid)

    def chunk_path(self, total, offset, **kwargs):
        params = dict(uid=self.uid, total=total, offset=offset)
        if offset == 0:
            params.update(name="截图 + #1.png", mime="image/png")
        params.update(kwargs)
        return "/upload-chunk?" + urlencode(params)

    def check_file(self, result, data):
        self.assertEqual(result["stage"], "done")
        self.assertEqual(result["received"], len(data))
        self.assertEqual(result["total"], len(data))
        meta, = result["files"]
        self.assertEqual(meta["size"], len(data))
        self.assertEqual(meta["name"], "截图 + #1.png")
        self.assertEqual(meta["mime"], "image/png")
        self.assertEqual((self.root / meta["rel_path"]).read_bytes(), data)
        return meta["id"]

    def test_resume_after_disconnect_and_restart(self):
        data = bytes(range(256)) * 800
        size = len(data)
        self.assertFalse(self.status()["found"])
        path = self.chunk_path(size, 0)
        # Simulate a phone that has uploaded just part of its first chunk.
        prefix = data[:40501]
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request("POST", self.base + path, prefix, {
                "Content-Type": "application/octet-stream", "Content-Length": str(size),
                "Connection": "close",
            })
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                progress = self.status()
                if progress.get("received") == len(prefix):
                    break
                time.sleep(0.02)
            self.assertEqual(progress["stage"], "receiving")
            self.assertEqual(progress["received"], len(prefix))
            conn.sock.shutdown(socket.SHUT_WR)
            try:
                conn.getresponse().read()
            except ConnectionError:
                pass
        self.stop_server()
        self.start_server()
        offset = self.status()["received"]
        self.assertEqual(offset, len(prefix))
        done = self.request(self.chunk_path(size, offset), data[offset:])
        self.check_file(done, data)

    def test_lost_final_ack_recovery_and_replay(self):
        data = b"head-tail"
        size = len(data)
        progress = self.request(self.chunk_path(size, 0), data[:4])
        self.assertEqual(progress["received"], 4)
        bad = self.request(self.chunk_path(size, 5), data[5:], expected=409)
        self.assertEqual(bad["received"], 4)
        path = self.chunk_path(size, 4)
        # Lose the final response body. Only the upload token survives.
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request("POST", self.base + path, data[4:], {
                "Content-Type": "application/octet-stream", "Connection": "close",
            })
            conn.getresponse().close()
        self.stop_server()
        self.start_server()
        recovered = self.check_file(self.status(), data)
        replay = self.request(path, data[4:])
        self.assertEqual(self.check_file(replay, data), recovered)

    def test_concurrent_final_retries_save_once(self):
        path = self.chunk_path(3, 0)
        barrier = threading.Barrier(2, timeout=5)

        def finish(_):
            barrier.wait()
            return self.check_file(self.request(path, b"abc"), b"abc")

        uploads = self.root / "data" / "uploads"
        before = set(uploads.glob("*/att_*"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(finish, range(2)))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(len(set(uploads.glob("*/att_*")) - before), 1)

    def test_invalid_chunks_do_not_create_uploads(self):
        for query, body, expected in (
            (self.chunk_path(1, 0, uid="invalid"), b"a", 400),
            (self.chunk_path(1, 0, name=""), b"a", 400),
            (self.chunk_path(1, 0, mime="image/png\r\n"), b"a", 400),
            (self.chunk_path(1, 0) + "&total=99", b"a", 400),
            (self.chunk_path(1, 0), b"", 400),
            (self.chunk_path(2, -1), b"a", 400),
            (self.chunk_path(1, 0), b"ab", 400),
            (self.chunk_path(25 * 1024 * 1024 + 1, 0), b"a", 413),
        ):
            with self.subTest(query=query):
                self.request(query, body, expected)
                self.assertFalse(self.status()["found"])

    def test_chunk_limit_checked_before_reading_body(self):
        limit = 512 * 1024
        path = self.chunk_path(limit + 1, 0)
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request("POST", self.base + path, headers={
                "Content-Type": "application/octet-stream", "Content-Length": str(limit + 1),
            })
            with conn.getresponse() as response:
                self.assertEqual(response.status, 413)
        self.assertFalse(self.status()["found"])
        first = b"a" * limit
        self.assertEqual(self.request(path, first)["received"], limit)
        # A stale retry still has a full-size body in flight. Its 409 with
        # the confirmed offset must reach the client without a TCP reset.
        conflict = self.request(path, first, expected=409)
        self.assertEqual(conflict["received"], limit)
        done = self.request(self.chunk_path(limit + 1, limit), b"b")
        self.check_file(done, first + b"b")

    def test_node_forwarding_preserves_metadata_and_receipt(self):
        # A second hop through the same disposable server exercises _node_route.
        node = {"id": "loop", "url": f"http://127.0.0.1:{self.port}"}
        (self.root / "nodes.json").write_text(json.dumps({"nodes": [node]}), encoding="utf-8")
        self.base = "/api/n/loop"
        data = b"\0\xff\xfe\x80"
        result = self.request(self.chunk_path(len(data), 0), data)
        self.assertEqual(self.check_file(self.status(), data), self.check_file(result, data))

    def test_pending_files_private_and_expired_bytes_not_reused(self):
        self.request(self.chunk_path(10, 0), b"old")
        pending = list(self.root.glob(f"data/uploads/*/{self.uid}.*"))
        self.assertEqual({p.suffix for p in pending}, {".part", ".json"})
        expired = time.time() - 2 * 86400
        for path in pending:
            query = urlencode({"path": str(path), "mode": "raw"})
            result = self.request("/local-file?" + query, expected=403)
            self.assertEqual(result["code"], "SENSITIVE_DENIED")
            os.utime(path, (expired, expired))
        self.assertFalse(self.status()["found"])
        result = self.request(self.chunk_path(3, 0), b"new")
        self.check_file(result, b"new")

    def test_existing_multipart_client(self):
        body = (b'--fixture\r\nContent-Disposition: form-data; name="files"; filename="legacy.txt"\r\n'
                b'Content-Type: text/plain\r\n\r\nlegacy\r\n--fixture--\r\n')
        result = self.request("/attachments?uid=legacy", body, content_type="multipart/form-data; boundary=fixture")
        meta, = result["files"]
        self.assertEqual((self.root / meta["rel_path"]).read_bytes(), b"legacy")
        self.assertEqual(self.request("/attachments/progress?uid=legacy")["stage"], "done")

    def test_workspace_import_requires_bound_session_and_never_overwrites(self):
        ws = self.root / "workspace"
        ws.mkdir()
        sid = "draft-codex-1234"
        payload = b"unchanged bytes"
        result = self.request(self.chunk_path(len(payload), 0), payload)
        meta = result["files"][0]
        drafts = {sid: {"id": sid, "agent": "codex", "cwd": str(ws), "created_ms": int(time.time() * 1000)}}
        (self.root / "data" / "bridge_drafts.json").write_text(json.dumps(drafts), encoding="utf-8")
        body = dict(agent="codex", id=sid, ws=str(ws), name=meta["name"], attachmentId=meta["id"])

        def submit(status, **changed):
            return self.request("/fs/import-attachment", json.dumps({**body, **changed}).encode(),
                                status, "application/json")

        submit(403)
        body["confirmed"] = True
        submit(403, ws=str(self.root))
        submit(400, name="../elsewhere.png")
        submit(404, attachmentId="missing")
        self.assertFalse((ws / "BridgeImports").exists())
        rel = submit(200)["path"]
        self.assertEqual(rel, "BridgeImports/" + meta["name"])
        self.assertEqual((ws / rel).read_bytes(), payload)
        (ws / rel).write_bytes(b"earlier work")
        self.assertTrue(submit(409)["conflict"])
        copy = submit(200, copy=True)["path"]
        self.assertNotEqual(copy, rel)
        self.assertEqual((ws / copy).read_bytes(), payload)
        self.assertEqual((ws / rel).read_bytes(), b"earlier work")
        self.assertTrue(submit(409, copy=True)["conflict"])


if __name__ == "__main__":
    unittest.main()
