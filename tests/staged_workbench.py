"""Boot a private code-only copy without supervisor, user data or background workers."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
BOOT=r"""
import agy_bridge as bridge
import threading
from http.server import ThreadingHTTPServer
from verify_workbench import verify
server = ThreadingHTTPServer(("127.0.0.1",0),bridge.Handler)
worker = threading.Thread(target=server.serve_forever,daemon=True)
worker.start()
try:
    print(verify(server.server_port,open("VERSION").read().strip()))
finally:
    server.shutdown()
    server.server_close()
"""
if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        dest=Path(tmp)
        for name in ("bridge","static"):
            shutil.copytree(ROOT/name,dest/name,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        for file in [*ROOT.glob("*.py"), ROOT/"VERSION",ROOT/"index.html", ROOT/"scripts"/"verify_workbench.py"]:
            shutil.copyfile(file,dest/file.name)
        env=dict(os.environ,HOME=tmp,USERPROFILE=tmp,CODEX_HOME=str(dest/".codex"),
                 APPDATA=tmp,LOCALAPPDATA=tmp,PYTHONUTF8="1")
        subprocess.run([sys.executable,"-c",BOOT],env=env,cwd=tmp,check=True,timeout=75)
