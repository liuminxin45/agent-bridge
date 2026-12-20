"""Interactive Question Card & Plan workflow manager for Antigravity and Codex."""

import copy
import json
import os
import re
import threading
import time
import uuid

from .wal import atomic_json_save, safe_json_load


_STEP_STATUS_MAP = {
    "pending": "pending",
    "inprogress": "in_progress",
    "in_progress": "in_progress",
    "completed": "completed",
    "done": "completed",
    "skipped": "skipped",
    "failed": "failed",
}


def normalize_step_status(raw):
    key = str(raw or "pending").strip().lower().replace("-", "_")
    return _STEP_STATUS_MAP.get(key, "pending")


def _coerce_json_list(val):
    """Coerce a list or JSON-encoded (possibly truncated) list/container string into a list."""
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return parsed
            if isinstance(parsed, dict):
                for k in ("steps", "entries", "plan", "questions"):
                    if isinstance(parsed.get(k), list):
                        return parsed[k]
                return []
        except json.JSONDecodeError:
            recovered = []
            for m in re.finditer(r"\{[^{}]*\}", s):
                try:
                    obj = json.loads(m.group(0))
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    recovered.append(obj)
            if recovered:
                return recovered
        except Exception:
            pass
    return []


def _coerce_json_dict(val):
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return {}
        try:
            parsed = json.loads(s)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def normalize_agy_steps(args):
    """Normalize Antigravity `update_steps` args into unified planSteps."""
    if isinstance(args, str):
        s = args.strip()
        if not s:
            return []
        try:
            args = json.loads(s)
        except Exception:
            args = {"steps": _coerce_json_list(s)}
    if isinstance(args, list):
        raw_items = args
    elif isinstance(args, dict):
        raw_val = args.get("steps")
        if raw_val is None:
            raw_val = args.get("entries")
        raw_items = _coerce_json_list(raw_val)
    else:
        return []
    out = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("step") or "").strip()
        if not title:
            continue
        out.append({
            "step": title[:240],
            "status": normalize_step_status(item.get("status")),
        })
    return out


def normalize_codex_plan(params):
    """Normalize Codex `turn/plan/updated` params into unified planSteps + explanation."""
    if isinstance(params, str):
        s = params.strip()
        if not s:
            return [], ""
        try:
            params = json.loads(s)
        except Exception:
            params = {"plan": _coerce_json_list(s)}
    if isinstance(params, list):
        raw_items = params
        expl = ""
    elif isinstance(params, dict):
        raw_val = params.get("plan")
        if raw_val is None:
            raw_val = params.get("steps")
        raw_items = _coerce_json_list(raw_val)
        expl = str(params.get("explanation") or "").strip()
    else:
        return [], ""
    out = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        step = str(item.get("step") or item.get("title") or "").strip()
        if not step:
            continue
        out.append({
            "step": step[:240],
            "status": normalize_step_status(item.get("status")),
        })
    return out, expl


def normalize_codex_user_input(params):
    """Normalize Codex `item/tool/requestUserInput` params into unified question list."""
    out = []
    for idx, q in enumerate(_coerce_json_list((params or {}).get("questions"))):
        if not isinstance(q, dict):
            continue
        qid = str(q.get("id") or f"q_{idx}")
        opts = []
        for opt in _coerce_json_list(q.get("options")):
            if isinstance(opt, dict):
                lbl = str(opt.get("label") or opt.get("value") or "").strip()
                if lbl:
                    opts.append({
                        "value": lbl,
                        "label": lbl,
                        "description": str(opt.get("description") or "").strip(),
                    })
            elif isinstance(opt, str) and opt.strip():
                opts.append({"value": opt.strip(), "label": opt.strip(), "description": ""})
        out.append({
            "id": qid,
            "header": str(q.get("header") or "").strip(),
            "question": str(q.get("question") or "").strip(),
            "multiSelect": False,
            "allowOther": bool(q.get("isOther", False)) or (len(opts) == 0),
            "isSecret": bool(q.get("isSecret", False)),
            "options": opts,
        })
    return out


def normalize_agy_ask_question(args, msg_ts=0):
    """Normalize Antigravity `ask_question` tool args into unified question list."""
    args_dict = _coerce_json_dict(args)
    out = []
    for idx, q in enumerate(_coerce_json_list(args_dict.get("questions"))):
        if not isinstance(q, dict):
            continue
        opts = []
        for opt in _coerce_json_list(q.get("options")):
            if isinstance(opt, dict):
                lbl = str(opt.get("label") or opt.get("value") or "").strip()
                desc = str(opt.get("description") or "").strip()
            else:
                lbl = str(opt or "").strip()
                desc = ""
            if lbl:
                opts.append({"value": lbl, "label": lbl, "description": desc})
        out.append({
            "id": f"q_{idx}",
            "header": str(q.get("header") or "").strip(),
            "question": str(q.get("question") or "").strip(),
            "multiSelect": bool(q.get("is_multi_select", False)),
            "allowOther": True,
            "isSecret": False,
            "options": opts,
        })
    return out


def agy_review_details(params, cwd=""):
    """ACP option ids are opaque. Only an unambiguous, single-use kind can be selected."""
    tool = params.get("toolCall")
    tool = tool if isinstance(tool, dict) else {}
    opts = params.get("options")
    opts = [o for o in opts if isinstance(o, dict)] if isinstance(opts, list) else []
    ids = [o.get("optionId") for o in opts]
    result = {}
    for kind, action in [("allow_once", "allow_once"), ("reject_once", "reject")]:
        candidates = [o.get("optionId") for o in opts if o.get("kind") == kind]
        if len(candidates) == 1:
            oid = candidates[0]
            if isinstance(oid, str) and oid.strip() and ids.count(oid) == 1:
                result[action] = oid
    details = {"operation": "tool", "cwd": str(cwd or ""),
               "reason": str(tool.get("title") or tool.get("name") or "Antigravity 请求执行工具"),
               "command": copy.deepcopy(tool.get("rawInput")),
               "changes": {k: copy.deepcopy(tool[k]) for k in ("locations", "content") if tool.get(k)}}
    details["canApprove"] = bool(result.get("allow_once") and
                                 (details["command"] or details["changes"]))
    if not details["canApprove"]:
        result.pop("allow_once", None)
        details["reason"] += "。缺少可核实的操作内容或单次权限，请在原生端确认"
    return details, result


def normalize_agy_permission_options(params):
    """Normalize ACP `session/request_permission` request into a single interactive question."""
    tool_call = (params or {}).get("toolCall") or {}
    title = str(tool_call.get("title") or tool_call.get("name") or "需要权限确认").strip()
    opts = []
    for opt in ((params or {}).get("options") or []):
        if not isinstance(opt, dict):
            continue
        oid = str(opt.get("optionId") or "").strip()
        lbl = str(opt.get("name") or opt.get("label") or oid).strip()
        if oid:
            opts.append({"value": oid, "label": lbl or oid, "description": str(opt.get("kind") or "")})
    return [{
        "id": "permission",
        "header": "权限请求",
        "question": title,
        "multiSelect": False,
        "allowOther": False,
        "isSecret": False,
        "options": opts,
    }]


def build_codex_rpc_answers(questions, user_answers):
    """Format user responses into Codex ToolRequestUserInputResponse `{answers: {id: {answers: [...]}}}`."""
    result = {}
    ans_map = user_answers if isinstance(user_answers, dict) else {}
    for q in (questions or []):
        qid = str(q.get("id") or "")
        if not qid:
            continue
        val = ans_map.get(qid)
        if val is None and isinstance(user_answers, list):
            # Fallback positional matching if client sent list
            val = user_answers
        if isinstance(val, dict) and "answers" in val:
            arr = val["answers"]
        elif isinstance(val, list):
            arr = val
        elif val is None:
            arr = []
        else:
            arr = [val]
        cleaned = [str(x).strip() for x in arr if str(x).strip()]
        result[qid] = {"answers": cleaned}
    return {"answers": result}


def format_fallback_reply(record, user_answers, action="submit", note=""):
    """Format interactive card answer as a clear text prompt to resume non-blocking sessions."""
    kind = record.get("kind") or "question"
    if kind == "plan_review":
        act = str(action or "approve").lower()
        if act in ("approve", "accept", "execute"):
            extra = f"\n补充说明：{note.strip()}" if str(note or "").strip() else ""
            return "已批准该计划。请切换为执行模式并按计划开始实施。" + extra
        reason = str(note or "").strip() or "请根据以下意见修改计划后再提交审阅。"
        return f"暂不执行该计划，请按以下反馈修订计划：\n{reason}"

    lines = []
    ans_map = user_answers if isinstance(user_answers, dict) else {}
    for q in (record.get("questions") or []):
        qid = str(q.get("id") or "")
        qtxt = str(q.get("header") or q.get("question") or qid).strip()
        val = ans_map.get(qid)
        if isinstance(val, list):
            val_str = "、".join(str(x) for x in val if str(x).strip())
        else:
            val_str = str(val or "").strip()
        if val_str:
            lines.append(f"- {qtxt}: {val_str}")
    if not lines and str(note or "").strip():
        lines.append(str(note).strip())
    return "\n".join(lines) if lines else "请继续。"


class InteractionConflict(ValueError):
    """The underlying turn or another client has already settled this request."""


CODEX_APPROVALS = {
    "item/commandExecution/requestApproval": "command",
    "item/fileChange/requestApproval": "files",
    "item/permissions/requestApproval": "permissions",
    "applyPatchApproval": "files",
    "execCommandApproval": "command",
}


def codex_review_details(method, params, cwd=""):
    """Only the pending client sees the exact requested operation. Never offer persistent grants."""
    kind = CODEX_APPROVALS[method]
    details = {"operation": kind, "cwd": str(params.get("cwd") or cwd or ""),
               "reason": str(params.get("reason") or "")}
    decisions = params.get("availableDecisions")
    details["canApprove"] = decisions is None or (isinstance(decisions, list) and "accept" in decisions)
    for key in ("command", "networkApprovalContext", "additionalPermissions", "permissions",
                "grantRoot", "fileChanges", "changes", "environmentId"):
        if params.get(key) is not None:
            details[key] = copy.deepcopy(params[key])
    if kind == "command" and not (params.get("command") or params.get("networkApprovalContext")):
        details["canApprove"] = False
    if kind == "files" and not (details.get("fileChanges") or details.get("changes")):
        # A root alone does not identify the actual files that will be changed.
        details["canApprove"] = False
    if kind == "permissions" and not params.get("permissions"):
        details["canApprove"] = False
    return details


def codex_review_result(method, params, granted=False):
    """Never accept a policy amendment, an entire session or a model-supplied decision."""
    if method == "item/permissions/requestApproval":
        return {"permissions": (params.get("permissions") or {}) if granted else {}, "scope": "turn"}
    if method in ("applyPatchApproval", "execCommandApproval"):
        return {"decision": "approved" if granted else "abort"}
    choices = params.get("availableDecisions")
    if granted and (choices is None or "accept" in choices):
        return {"decision": "accept"}
    return {"decision": "cancel" if choices and "decline" not in choices else "decline"}


class PendingInteractionManager:
    """Thread-safe manager for live suspended RPC interactions and offline cards."""

    def __init__(self, store_path):
        self.store_path = store_path
        self._lock = threading.RLock()
        self._records = {}     # interactionId -> dict
        self._waiters = {}     # interactionId -> {"ev": Event, "response": dict|None}
        self._loaded = False

    def _ensure_loaded_unlocked(self):
        if self._loaded:
            return
        self._loaded = True
        raw = safe_json_load(self.store_path, {})
        if isinstance(raw, dict):
            now_ms = int(time.time() * 1000)
            cutoff = now_ms - 7 * 86400 * 1000
            for iid, rec in raw.items():
                if not isinstance(rec, dict):
                    continue
                if int(rec.get("createdMs") or 0) < cutoff:
                    continue
                # Any live waiter from a crashed process cannot still be suspended
                if rec.get("live") and rec.get("status") == "pending":
                    rec = dict(rec)
                    rec["live"] = False
                    if rec.get("rpcId") is not None:
                        rec["status"] = "expired"
                # Approvals never cross an RPC lifetime, including legacy prompts.
                if rec.get("kind") == "permission" and rec.get("status") == "pending":
                    rec = dict(rec)
                    rec["live"] = False
                    rec["status"] = "expired"
                self._records[iid] = rec

    def _persist_unlocked(self):
        # Keep live waiters even under load. Command arguments and permission paths
        # are private to the active RPC and must not be written to disk.
        items = sorted(self._records.items(), key=lambda kv: int(kv[1].get("createdMs") or 0))
        if len(items) > 200:
            self._records = dict([(i, r) for i, r in items[:-200] if i in self._waiters] + items[-200:])
        atomic_json_save(self.store_path, {i: r for i, r in self._records.items() if r.get("kind") != "permission"})

    def create_live(self, agent, session_id, kind, questions, *, turn_id="", rpc_id=None, plan="",
                    review=None, timeout_s=900, guard=None):
        now_ms = int(time.time() * 1000)
        iid = "ix_" + uuid.uuid4().hex[:14]
        rec = {
            "interactionId": iid,
            "agent": str(agent),
            "sessionId": str(session_id),
            "turnId": str(turn_id or ""),
            "rpcId": rpc_id,
            "kind": str(kind or "question"),
            "status": "pending",
            "live": True,
            "questions": list(questions or []),
            "plan": str(plan or ""),
            "createdMs": now_ms,
            "resolvedMs": 0,
            "answers": None,
            "version": uuid.uuid4().hex,
            "expiresMs": now_ms + int(timeout_s * 1000),
        }
        if kind == "permission":
            rec["review"] = copy.deepcopy(review or {})
        ev = threading.Event()
        with self._lock:
            self._ensure_loaded_unlocked()
            # Expire previous pending live interactions for same session/kind if superseded
            for prev in self._records.values():
                if (
                    kind != "permission" and prev.get("agent") == rec["agent"]
                    and prev.get("sessionId") == rec["sessionId"]
                    and prev.get("status") == "pending"
                    and prev.get("kind") == rec["kind"]
                ):
                    prev["status"] = "expired"
                    prev["live"] = False
                    waiter = self._waiters.pop(prev["interactionId"], None)
                    if waiter:
                        waiter["ev"].set()
            self._records[iid] = rec
            self._waiters[iid] = {"ev": ev, "response": None, "guard": guard,
                                  "deadline": time.monotonic() + timeout_s}
            if kind != "permission":
                self._persist_unlocked()
        return copy.deepcopy(rec), ev

    def upsert_static(self, interaction_id, agent, session_id, kind, questions, *, plan="", created_ms=0):
        """Register or fetch an interaction parsed from persisted transcripts."""
        with self._lock:
            self._ensure_loaded_unlocked()
            existing = self._records.get(interaction_id)
            if existing:
                return copy.deepcopy(existing)
            now_ms = int(time.time() * 1000)
            ag = str(agent)
            sid = str(session_id)
            kd = str(kind or "question")
            for prev in self._records.values():
                if (
                    not prev.get("live")
                    and prev.get("agent") == ag
                    and prev.get("sessionId") == sid
                    and prev.get("kind") == kd
                    and prev.get("status") == "pending"
                ):
                    prev["status"] = "resolved"
                    prev["resolvedMs"] = now_ms
            rec = {
                "interactionId": interaction_id,
                "agent": ag,
                "sessionId": sid,
                "turnId": "",
                "rpcId": None,
                "kind": kd,
                "status": "pending",
                "live": False,
                "questions": list(questions or []),
                "plan": str(plan or ""),
                "createdMs": int(created_ms or now_ms),
                "resolvedMs": 0,
                "answers": None,
            }
            self._records[interaction_id] = rec
            self._persist_unlocked()
            return copy.deepcopy(rec)

    def sync_static_active(self, agent, session_id, active_ids):
        """Mark stale non-live pending interactions not in `active_ids` as resolved."""
        ag = str(agent)
        sid = str(session_id)
        keep = set(active_ids or ())
        now_ms = int(time.time() * 1000)
        with self._lock:
            self._ensure_loaded_unlocked()
            changed = False
            for iid, rec in self._records.items():
                if (
                    not rec.get("live")
                    and rec.get("agent") == ag
                    and rec.get("sessionId") == sid
                    and rec.get("status") == "pending"
                    and iid not in keep
                ):
                    rec["status"] = "resolved"
                    rec["resolvedMs"] = now_ms
                    changed = True
            if changed:
                self._persist_unlocked()

    def wait_for_response(self, interaction_id, timeout_s=900, abort_check=None):
        """Wait for client submission while checking `abort_check()` so subprocess exits don't hang."""
        with self._lock:
            waiter = self._waiters.get(interaction_id)
        if not waiter:
            return None
        ev = waiter["ev"]
        deadline = min(time.monotonic() + float(timeout_s), waiter["deadline"])
        while time.monotonic() < deadline:
            if ev.wait(timeout=0.35):
                with self._lock:
                    resp = waiter.get("response")
                    self._waiters.pop(interaction_id, None)
                    return copy.deepcopy(resp)
            if abort_check and abort_check():
                self.expire_by_id(interaction_id)
                return None
        self.expire_by_id(interaction_id)
        return None

    def get(self, interaction_id):
        with self._lock:
            self._ensure_loaded_unlocked()
            rec = self._records.get(interaction_id)
            return copy.deepcopy(rec) if rec else None

    def list_pending(self, session_id="", agent="", *, include_review=False):
        with self._lock:
            self._ensure_loaded_unlocked()
            out = []
            for rec in self._records.values():
                if rec.get("status") != "pending":
                    continue
                if session_id and rec.get("sessionId") != session_id:
                    continue
                if agent and rec.get("agent") != agent:
                    continue
                if rec.get("kind") == "permission" and not include_review:
                    # Transcript caches and reconnect snapshots need a hint, never raw command arguments.
                    out.append({k: rec.get(k) for k in (
                        "interactionId", "sessionId", "agent", "turnId", "kind", "status", "createdMs", "expiresMs")})
                else:
                    out.append(copy.deepcopy(rec))
            out.sort(key=lambda r: int(r.get("createdMs") or 0))
            return out

    def respond(self, interaction_id, answers=None, action="submit", note="", *, expected=None):
        """Resolve an interaction; wakes live RPC waiter if active or builds fallback text."""
        now_ms = int(time.time() * 1000)
        with self._lock:
            self._ensure_loaded_unlocked()
            rec = self._records.get(interaction_id)
            if not rec:
                raise KeyError(f"未找到交互请求: {interaction_id}")
            waiter = self._waiters.get(interaction_id)
            if rec.get("kind") == "permission":
                if not waiter or not rec.get("live") or rec.get("status") != "pending":
                    raise InteractionConflict("授权请求已处理或已过期")
                if not expected or any(expected.get(k) != rec.get(k) for k in ("version", "agent", "sessionId", "turnId")):
                    raise InteractionConflict("授权请求已变化，请刷新待处理列表")
                if action not in ("allow_once", "reject") or (action == "allow_once" and (
                        expected.get("confirmed") is not True or not rec["review"].get("canApprove"))):
                    raise ValueError("此请求缺少有效的单次授权确认")
                answers, note = None, ""
            if rec.get("status") == "expired" or (rec.get("status") == "pending" and rec.get("live") and (not waiter
                    or time.monotonic() >= waiter["deadline"] or now_ms >= rec["expiresMs"]
                    or (waiter["guard"] and not waiter["guard"]()))):
                self.expire_by_id(interaction_id)
                raise InteractionConflict("当前回合已结束或请求已过期")
            if rec.get("status") == "resolved":
                return {
                    "ok": True,
                    "already_resolved": True,
                    "live_delivered": False,
                    "record": copy.deepcopy(rec),
                    "fallback_text": "",
                }
            rec["status"] = "resolved"
            rec["resolvedMs"] = now_ms
            rec["answers"] = copy.deepcopy(answers)
            rec["action"] = str(action or "submit")
            rec["note"] = str(note or "")

            live_delivered = False
            if waiter is not None:
                waiter["response"] = {
                    "answers": copy.deepcopy(answers),
                    "action": rec["action"],
                    "note": rec["note"],
                }
                waiter["ev"].set()
                live_delivered = True
            if rec.get("kind") == "permission":
                rec.pop("review", None)
            else:
                self._persist_unlocked()
            rec_copy = copy.deepcopy(rec)

        fallback_text = "" if live_delivered else format_fallback_reply(rec_copy, answers, action=action, note=note)
        return {
            "ok": True,
            "already_resolved": False,
            "live_delivered": live_delivered,
            "record": rec_copy,
            "fallback_text": fallback_text,
        }

    def expire_by_id(self, interaction_id):
        with self._lock:
            self._ensure_loaded_unlocked()
            rec = self._records.get(interaction_id)
            if rec and rec.get("status") == "pending":
                rec["status"] = "expired"
                rec["live"] = False
                if rec.get("kind") == "permission":
                    rec.pop("review", None)
                else:
                    self._persist_unlocked()
            w = self._waiters.pop(interaction_id, None)
            if w:
                w["ev"].set()

    def expire_session(self, agent, session_id):
        with self._lock:
            self._ensure_loaded_unlocked()
            changed = False
            for iid, rec in self._records.items():
                if rec.get("agent") == agent and rec.get("sessionId") == session_id and rec.get("status") == "pending":
                    rec["status"] = "expired"
                    rec["live"] = False
                    rec.pop("review", None)
                    w = self._waiters.pop(iid, None)
                    if w:
                        w["ev"].set()
                    changed = True
            if changed:
                self._persist_unlocked()


_DEFAULT_MGR = None
_MGR_LOCK = threading.Lock()


def get_interaction_manager(base_dir=None):
    global _DEFAULT_MGR
    if _DEFAULT_MGR is None:
        with _MGR_LOCK:
            if _DEFAULT_MGR is None:
                root = base_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                _DEFAULT_MGR = PendingInteractionManager(os.path.join(root, "data", "pending_interactions.json"))
    return _DEFAULT_MGR
