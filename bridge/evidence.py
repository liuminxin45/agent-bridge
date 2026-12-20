"""Read only terminal Easel receipts. Never import or start Easel services."""
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3


_RUNTIME = r"D:\Services\EaselWorkbench"
_GAME_ID = re.compile(r"[a-f0-9]{32}")
_RADAR = "game-opportunities"
_ACTIONS = {"check": "项目检查", "web": "网页试玩构建", "windows": "Windows 打包"}


def _local(value):
    if not isinstance(value, str) or not value or value.startswith(("//", "\\\\")):
        raise ValueError
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or path.drive.startswith("\\"):
        raise ValueError
    return path


def _verified(path, *, directory=False):
    if path.resolve(strict=True) != path or not (path.is_dir() if directory else path.is_file()):
        raise ValueError
    return path


def _config(path):
    with _verified(path).open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError
    return json.loads(raw.decode("utf-8-sig"))


def _projects(games, workspace):
    source = os.environ.get("EASEL_GAMES_SOURCE_ROOT")
    if source is None:
        source = _config(games / "settings.json")["sourceRoot"]
    root = _verified(_local(source), directory=True)
    # Do not stat a path supplied by a caller until the trusted registry binds it.
    if workspace != root and not workspace.is_relative_to(root):
        raise ValueError
    manifest = _config(root / "projects.json")
    entries = manifest["projects"] if isinstance(manifest, dict) else manifest
    if not isinstance(entries, list) or not 0 < len(entries) <= 1000:
        raise ValueError
    seen, paths, allowed = set(), set(), {}
    for entry in entries:
        pid = entry["id"]
        if (not re.fullmatch("[a-z0-9-]{1,128}", pid) or pid in seen
                or entry["engine"] not in ("web", "godot", "maker")):
            raise ValueError
        seen.add(pid)
        relative = Path(entry.get("path") or f"games/{pid}")
        if relative.anchor or ".." in relative.parts or not relative.parts or ":" in str(relative):
            raise ValueError
        project = root / relative
        if project in paths:
            raise ValueError
        paths.add(project)
        if workspace in (root, project):
            allowed[pid] = project
    if not allowed:
        raise ValueError
    _verified(workspace, directory=True)
    return allowed


def _one(path, statement, args=()):
    _verified(path)
    wal = path.with_name(path.name + "-wal")
    if path.with_name(path.name + "-journal").exists():
        raise ValueError
    # Avoid creating WAL/SHM files. An active WAL needs its existing index.
    if wal.exists():
        _verified(wal)
        _verified(path.with_name(path.name + "-shm"))
        mode = "?mode=ro"
    else:
        mode = "?mode=ro&immutable=1"
    with closing(sqlite3.connect(path.as_uri() + mode, uri=True, timeout=0.25)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        # SQLite 3.38 rejects unrelated Easel json_extract expression indexes
        # while parsing the schema under trusted_schema=OFF. Resolve real tables
        # first, then run the fixed query with schema functions restricted.
        expected = {"game_runs"} if path.name == "runs.sqlite" else {
            "collection_run_tasks", "collection_tasks", "collection_slots", "collection_runs"}
        tables = {r[1] for r in db.execute("PRAGMA main.table_list") if r[2] == "table"}
        if not expected <= tables:
            raise ValueError
        db.execute("PRAGMA trusted_schema=OFF")
        row = db.execute(statement, args).fetchone()
        if row is None:
            raise ValueError
        return row


def _stamp(value):
    if not isinstance(value, str) or len(value) > 48 or datetime.fromisoformat(value).tzinfo is None:
        raise ValueError
    return value


def _radar(data):
    # A scheduled slot can reuse a task. Select the original receipt once,
    # never count the joined slots or the individual provider observations.
    row = _one(data / "desk.sqlite", """
        SELECT r.id, t.status, t.finished_at, t.inserted, t.selected, t.duplicates
          FROM collection_tasks t
          JOIN collection_run_tasks l ON t.id=l.task_id
          JOIN collection_runs r ON r.id=l.run_id
         WHERE t.source_id=? AND r.scope=? AND r.trigger='scheduled'
           AND t.status IN ('completed','partial','failed','blocked')
           AND EXISTS (SELECT 1 FROM collection_slots s
                        WHERE s.task_id=t.id AND s.source_id=t.source_id)
         ORDER BY t.finished_at DESC, r.id LIMIT 1
    """, (_RADAR, _RADAR))
    added, selected, duplicates = row["inserted"], row["selected"], row["duplicates"]
    if (not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", row["id"])
            or not all(isinstance(v, int) and v >= 0 for v in (added, selected, duplicates))
            or added > selected):
        raise ValueError
    status = "failed" if row["status"] == "blocked" else row["status"]
    summary = f"游戏赛事日采集新增 {added} 项，更新 {selected - added} 项"
    if status == "partial":
        summary += "，部分来源未完成"
    elif status == "failed":
        summary = "游戏赛事日采集失败，请在 Easel 查看来源状态"
    return {"connected": True, "kind": "radar", "runId": row["id"], "status": status,
            "updatedAt": _stamp(row["finished_at"]), "projectId": "", "version": "", "playUrl": "",
            "summary": summary, "inserted": added, "updated": selected - added, "duplicates": duplicates}


def _game(games, projects, run_id):
    if run_id and not _GAME_ID.fullmatch(run_id):
        raise ValueError
    placeholders = ",".join("?" for _ in projects)
    row = _one(games / "runs.sqlite", f"""
        SELECT id, project_id, action, status, updated_at, source_digest,
               substr(message,1,256) AS detail, substr(artifact,1,65536) AS artifact
          FROM game_runs
         WHERE project_id IN ({placeholders}) AND (?='' OR id=?)
           AND status IN ('completed','failed','interrupted')
         ORDER BY updated_at DESC, id DESC LIMIT 1
    """, (*projects, run_id, run_id))
    _verified(projects[row["project_id"]], directory=True)
    rid, action, status = row["id"], row["action"], row["status"]
    digest = row["source_digest"] or ""
    if not _GAME_ID.fullmatch(rid) or (digest and not re.fullmatch("[a-f0-9]{64}", digest)):
        raise ValueError
    play = ""
    if status == "completed":
        if not digest:
            raise ValueError
        summary = _ACTIONS[action] + "完成"
        if action == "web":
            document = json.loads(row["artifact"])
            expected = f"/api/games/runs/{rid}/play/"
            if document["kind"] != "web-zip" or document["playUrl"] != expected:
                raise ValueError
            if not _verified(games / "runs" / rid / "play" / "index.html").stat().st_size:
                raise ValueError
            play = expected
    elif status == "interrupted":
        summary = _ACTIONS[action] + "中断"
    else:
        # Do not expose engine logs, raw exception messages or host paths.
        detail = row["detail"] or ""
        code = re.search(r"错误码 (-?[0-9]{1,10}) 退出", detail)
        summary = _ACTIONS[action] + ("超时" if "超时" in detail else "失败")
        if code:
            summary += f"，退出码 {code[1]}"
    return {"connected": True, "kind": "game", "runId": rid, "projectId": row["project_id"],
            "status": status, "updatedAt": _stamp(row["updated_at"]), "action": action,
            "version": digest[:12], "sourceDigest": digest, "playUrl": play, "summary": summary}


def lookup(workspace: str, run_id: str = "") -> dict:
    """Resolve a trusted game workspace to one stable external receipt."""
    radar = run_id == "radar"
    try:
        if not isinstance(run_id, str):
            raise ValueError
        root = _local(os.environ.get("AGENT_BRIDGE_EASEL_ROOT", _RUNTIME))
        data = _verified(root / "data", directory=True)
        games = _verified(data / "games", directory=True)
        projects = _projects(games, _local(workspace))
        return _radar(data) if radar else _game(games, projects, run_id)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error):
        return {"connected": False, "kind": "radar" if radar else "game", "runId": "",
                "status": "disconnected", "version": "", "playUrl": "", "summary": "未连接",
                "projectId": "", "updatedAt": ""}
