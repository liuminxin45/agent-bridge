#!/usr/bin/env python3
"""WorkBuddy 工作台 API 层：状态缓存 + 会话/历史投影 + 发送。

数据全部来自 wb_bridge 的原生 SDK 调用；本模块只做白名单投影与轻量去重，
不持久化重型队列状态（agent-bridge 的风格是无状态快照）。
"""
import hashlib
import json
import os
import pathlib
import re
import threading
import time
import uuid

from wb_bridge import client, native_pid, install_path, WBError

ROOT_METHODS = ('projectList', 'conversationList', 'conversationGet',
                'conversationCreate', 'conversationMarkRead', 'authStatus')
STATES = {'completed': 'completed', 'error': 'failed', 'cancelled': 'interrupted',
          'streaming': 'inProgress', 'pending': 'inProgress', 'running': 'inProgress'}

_status = {'ts': 0, 'value': None}
_status_lock = threading.Lock()
_send_locks = [threading.RLock() for _ in range(64)]


def send_guard(tid):
    return _send_locks[hash(tid) % len(_send_locks)]


def project_key(path):
    return 'wbp-' + hashlib.sha256(str(path).replace('\\', '/').rstrip('/').casefold().encode()).hexdigest()[:32]


def _text(message):
    return '\n'.join(b.get('text', '') for b in (message or {}).get('content', [])
                     if b.get('type') == 'text' and isinstance(b.get('text'), str))


def status(force=False):
    """带缓存的客户端状态（ready 缓存 10s，未就绪缩短至 2.5s 以便拉起客户端后及时识别）。"""
    now = time.time()
    with _status_lock:
        cached = _status['value']
        ttl = 10 if (isinstance(cached, dict) and cached.get('state') == 'ready') else 2.5
        if not force and cached is not None and now - _status['ts'] < ttl:
            return cached
    try:
        value = dict(client().probe() or {})
    except Exception as e:
        value = {'state': 'unavailable', 'installed': bool(install_path()), 'running': False,
                 'authenticated': False, 'version': '', 'capabilities': [], 'detail': str(e)[:120]}
    value.setdefault('installed', bool(install_path()))
    value['clientRunning'] = bool(value.get('running'))
    value['canLaunch'] = bool(value.get('installed') or install_path())
    with _status_lock:
        _status['ts'] = now
        _status['value'] = value
    return value


def reset_status_cache():
    with _status_lock:
        _status['ts'] = 0
        _status['value'] = None


def require_ready():
    s = status()
    if s.get('state') != 'ready':
        s = status(force=True)
    if s.get('state') != 'ready':
        st_code = s.get('state') or 'unavailable'
        err_code = st_code if st_code in ('not_installed', 'not_running', 'needs_login') else 'unavailable'
        raise WBError(err_code, s.get('detail', ''))
    return s


def projects():
    require_ready()
    value = client().call('projectList', [{}], timeout=20)
    rows = value.get('items', []) if isinstance(value, dict) else value
    seen, out = set(), []
    for p in rows:
        path = p.get('path') if isinstance(p, dict) else None
        if not isinstance(path, str):
            continue
        key = project_key(path)
        if key in seen:
            continue
        seen.add(key)
        out.append({'id': key, 'name': p.get('label') or pathlib.PureWindowsPath(path).name or path,
                    'roots': [{'path': path}], 'path': path})
    return {'ok': True, 'items': out}


def _native_threads():
    items = []
    for page in range(1, 101):
        result = client().call('conversationList', [{'transport': 'local', 'page': page, 'size': 100}], timeout=20)
        rows = result.get('items', []) if isinstance(result, dict) else result
        items.extend(x for x in rows if x.get('transport', 'local') == 'local'
                     and not x.get('parentConversationId') and x.get('kind') != 'subagent')
        if len(rows) < 100:
            break
    else:
        raise WBError('unavailable', '会话列表过大')
    return items


def _wb_stale_running(state, upd_ms):
    if state != 'inProgress':
        return state
    try:
        u = int(upd_ms or 0)
    except Exception:
        u = 0
    if u > 0 and (int(time.time() * 1000) - u) > 300000:
        return 'unknown'
    return state


def _summary(info):
    cwd = (info.get('space') or {}).get('cwd', '')
    upd = int(info.get('updatedAt') or 0)
    state = _wb_stale_running(info.get('state', ''), upd)
    return {'id': info.get('id', ''), 'title': info.get('title') or '新会话', 'cwd': cwd,
            'project_id': project_key(cwd) if cwd else None,
            'lm': info.get('updatedAt'), 'live': state,
            'lastProgressTs': upd,
            'progressSig': f"wb:{state}:{upd}",
            'unread': bool(info.get('unread')), 'kind': 'workbuddy',
            'pinned': bool(info.get('isPinned')),
            'ws': cwd, 'project': pathlib.PureWindowsPath(cwd).name if cwd else '',
            'steps': 0, 'archived': bool(info.get('archived') or info.get('lifecycle') == 'archived')}


def sessions(project=None, search='', archived=False):
    require_ready()
    rows = [_summary(x) for x in _native_threads() if bool(x.get('archived') or x.get('lifecycle') == 'archived') == bool(archived)]
    rows = [x for x in rows if (not project or (x['project_id'] or 'unassigned') == project)
            and search.casefold() in x['title'].casefold()]
    rows.sort(key=lambda x: x.get('lm') or 0, reverse=True)
    return {'ok': True, 'sessions': rows[:200]}


def transcript(tid, limit=100, full=False, *, history_only=False):
    require_ready()
    try:
        client().require_thread_protocol(tid)
        result = client().call('conversationGet', [tid], timeout=30)
    except WBError as e:
        if e.code in ('not_running', 'unavailable'):
            reset_status_cache()
        raise
    info = result.get('info') or {}
    if info.get('id') != tid:
        raise WBError('unavailable', '原生会话不匹配')
    native = result.get('history') or {}
    rows = native.get('requests', []) or []
    msgs = []
    live_steps = []
    for turn in rows:
        ts = int(turn.get('timestamp') or 0)
        user_text = _text(turn.get('userMessage'))
        if user_text:
            msgs.append({'role': 'user', 'text': user_text, 'ts': ts})
        state = STATES.get(turn.get('state'), 'inProgress')
        reply = _text(turn.get('assistantMessage'))
        if state == 'completed' and not history_only:
            reply, _ = capture_files(tid, reply)
        steps = []
        for idx_b, b in enumerate((turn.get('assistantMessage') or {}).get('content', [])):
            if not isinstance(b, dict):
                continue
            b_typ = str(b.get('type') or '')
            if b_typ in ('thinking', 'reasoning', 'thought'):
                th_txt = str(b.get('thinking') or b.get('text') or b.get('summary') or '').replace('\n', ' ').strip()
                steps.append({
                    'id': str(b.get('id') or f'wb_th_{ts}_{idx_b}'),
                    'kind': 'thought',
                    'name': '思考',
                    'summary': th_txt[:140],
                    'ts': ts,
                })
            elif b_typ == 'tool':
                name = b.get('name') or b.get('toolName') or 'tool'
                summary = b.get('summary') or b.get('title') or str(b.get('input') or '')[:120]
                steps.append({
                    'id': str(b.get('id') or b.get('toolCallId') or f'wb_tc_{ts}_{idx_b}'),
                    'kind': 'tool',
                    'name': str(name),
                    'summary': str(summary),
                    'ts': ts,
                })
        if not any(s.get('kind') == 'thought' for s in steps):
            turn_th = str(turn.get('thinking') or turn.get('reasoning') or '').replace('\n', ' ').strip()
            if turn_th:
                steps.insert(0, {'id': f'wb_th_{ts}_turn', 'kind': 'thought', 'name': '思考', 'summary': turn_th[:140], 'ts': ts})
        if reply:
            msg = {'role': 'assistant', 'text': reply if full else reply, 'ts': ts,
                   'phase': 'final_answer', 'status': state}
            pm = re.search(r'<proposed_plan>([\s\S]*?)</proposed_plan>', reply)
            if pm and pm.group(1).strip():
                msg['planReview'] = {'plan': pm.group(1).strip(), 'ts': ts}
            if steps:
                msg['steps'] = steps
                msg['stepCount'] = len(steps)
            msgs.append(msg)
        elif state == 'inProgress' and steps:
            live_steps = steps
    msgs.sort(key=lambda m: m.get('ts') or 0)
    for i, m in enumerate(msgs):
        m['idx'] = i
    try:
        import attachments as att_mod
        att_mod.attach_sidecar_to_msgs(tid, msgs)
    except Exception:
        pass
    if history_only:
        return {'ok': True, 'messages': msgs}
    ws_cwd = (info.get('space') or {}).get('cwd', '')
    proj_name = pathlib.PureWindowsPath(ws_cwd).name if ws_cwd else ''
    cfg = {}
    try:
        cfg = client().call('conversationConfig', [tid], timeout=8) or {}
    except Exception:
        cfg = {}
    model = (cfg.get('model') if isinstance(cfg, dict) else None) or info.get('model', '') or ''
    mode = (cfg.get('mode') if isinstance(cfg, dict) else None) or ''
    thought_level = (cfg.get('thoughtLevel') if isinstance(cfg, dict) else None) or ''
    upd = int(info.get('updatedAt') or 0)
    state = _wb_stale_running(info.get('state', ''), upd)
    return {'ok': True, 'title': info.get('title', ''), 'ws': ws_cwd,
            'project': proj_name, 'live': state, 'model': model,
            '_execution': execution(tid, result),
            'lastMsgTs': upd,
            'lastProgressTs': upd,
            'progressSig': f"wb:{state}:{upd}",
            'mode': mode, 'thoughtLevel': thought_level,
            'messages': msgs if limit is None else msgs[-limit:], 'liveSteps': live_steps,
            'liveStepCount': len(live_steps),
            'history_ready': bool(native.get('historyReady') or native.get('historyKnownEmpty')),
            'pending': bool(result.get('pending'))}


def _normalize_wb_models(raw_info):
    out = []
    seen = set()
    if not isinstance(raw_info, dict):
        return out
    cands = []
    for key in ('raw', 'variantsRaw'):
        val = raw_info.get(key)
        if isinstance(val, list):
            cands.extend(val)
        elif isinstance(val, dict):
            for subk in ('items', 'models', 'list', 'data'):
                if isinstance(val.get(subk), list):
                    cands.extend(val[subk])
    for item in cands:
        if isinstance(item, str):
            mid, name = item, item
        elif isinstance(item, dict):
            mid = str(item.get('id') or item.get('modelId') or item.get('model') or item.get('key') or item.get('value') or '').strip()
            name = str(item.get('name') or item.get('displayName') or item.get('label') or item.get('title') or mid).strip()
        else:
            continue
        if not mid or mid in seen:
            continue
        seen.add(mid)
        out.append({'id': mid, 'name': name or mid, 'efforts': []})
    return out


def models():
    require_ready()
    info = client().call('modelList', [], timeout=12) or {}
    items = _normalize_wb_models(info)
    # 若内置模型目录列表接口名未覆盖到，补充历史会话中已出现过的模型供选择与校验
    if not items:
        seen = set()
        for s in (sessions().get('sessions') or [])[:25]:
            try:
                cfg = client().call('conversationConfig', [s['id']], timeout=5) or {}
                mid = str(cfg.get('model') or '').strip()
                if mid and mid not in seen:
                    seen.add(mid)
                    items.append({'id': mid, 'name': mid, 'efforts': []})
            except Exception:
                continue
    return {
        'ok': True,
        'models': items,
        'switchable': True,
        'debug': {'modelKeys': info.get('modelKeys', []), 'variantKeys': info.get('variantKeys', []), 'via': info.get('via', '')},
    }


def model_current(tid):
    require_ready()
    cfg = client().call('conversationConfig', [tid], timeout=10) or {}
    return {
        'ok': True,
        'model': cfg.get('model') or '',
        'mode': cfg.get('mode') or '',
        'thoughtLevel': cfg.get('thoughtLevel') or '',
        'permissionMode': cfg.get('permissionMode') or '',
        'switchable': True,
    }


def model_update(tid, model=None, thought_level=None, mode=None):
    require_ready()
    patch = {}
    if model is not None and str(model).strip():
        patch['model'] = str(model).strip()
    if mode is not None and str(mode).strip():
        patch['mode'] = str(mode).strip()
    if thought_level is not None and str(thought_level).strip():
        patch['thoughtLevel'] = str(thought_level).strip()
    if not patch:
        return {'ok': False, 'error': '缺少 model 或 mode'}
    res = client().call('conversationSetConfig', [tid, patch], timeout=15) or {}
    verified = True
    if 'model' in patch and res.get('model') and res.get('model') != patch['model']:
        verified = False
    return {'ok': True, 'actual': res, 'verified': verified}


def capture_files(tid, reply):
    """仅捕获回复中明确交付的文件/图片（不扫磁盘）。返回 (reply, files)。"""
    return reply, []


def create(project_id):
    require_ready()
    projects_data = projects()
    proj = next((p for p in projects_data['items'] if p['id'] == project_id), None)
    if not proj:
        raise WBError('unavailable', '请选择有效的 WorkBuddy 工作区')
    if not pathlib.Path(proj['path']).is_dir():
        raise WBError('unavailable', '本机工作区目录不可用')
    client().require_thread_protocol  # 根级能力已在 require_ready 验证
    result = client().call('conversationCreate',
                           [{'cwd': proj['path'], 'title': '新会话', 'transport': 'local', 'isPlayground': False}],
                           timeout=30)
    info = (result or {}).get('info') or {}
    tid = info.get('id')
    if not tid:
        raise WBError('unavailable', '创建结果未返回会话 ID')
    return {'ok': True, 'id': tid, 'title': info.get('title', '新会话')}


def send(tid, content, mid='', attachments=None):
    require_ready()
    try:
        client().require_thread_protocol(tid)
    except WBError as e:
        if e.code in ('not_running', 'unavailable'):
            reset_status_cache()
        raise
    att_metas = []
    raw_text = str(content or '')
    if attachments:
        import attachments as att_mod
        text, att_metas = att_mod.build_text_with_attachments(raw_text, attachments)
    else:
        text = raw_text
    if not text.strip():
        raise WBError('unsupported', '消息内容为空')
    # The Bridge reserves (agent, session, mid) before entering this adapter.
    # Identical text sent under another mid is a new request.
    blocks = [{'type': 'text', 'text': text}]
    native_id = 'wb-' + uuid.uuid4().hex
    result = client().call('conversationPrompt',
                           [tid, blocks, {'clientRequestId': mid or uuid.uuid4().hex,
                                          '_meta': {'codebuddy.ai/conversationRequestId': native_id}}],
                           timeout=45)
    if att_metas:
        try:
            import attachments as att_mod
            att_mod.record_msg_attachments(tid, raw_text, att_metas)
        except Exception:
            pass
    if not result or result.get('accepted') is not True:
        raise RuntimeError('WorkBuddy 未确认接收，请核对会话记录')
    return {'ok': True, 'accepted': True, 'native_id': native_id}


def mark_read(tid):
    require_ready()
    client().call('conversationMarkRead', [tid], timeout=15)
    return {'ok': True}


def execution(tid, result=None):
    """Bind cancellation to exactly one active request from this conversation."""
    try:
        if result is None:
            if status().get('state') != 'ready':
                return None, ''
            result = client().call('conversationGet', [tid], timeout=8)
        info = result.get('info') or {}
        if info.get('id', tid) != tid:
            return None, ''
        rows = (result.get('history') or {}).get('requests', []) or []
        state = STATES.get(info.get('state'), info.get('state'))
        active = [r.get('id') for r in rows if STATES.get(r.get('state'), r.get('state')) == 'inProgress']
        if state == 'inProgress' or active:
            if _wb_stale_running('inProgress', int(info.get('updatedAt') or 0)) == 'unknown':
                return None, ''
            return True, (active[0] or '') if len(active) == 1 else ''
        terminal = ('idle', 'completed', 'failed', 'interrupted')
        if state in terminal or (rows and STATES.get(rows[-1].get('state'), rows[-1].get('state')) in terminal):
            return False, ''
    except Exception:
        pass
    return None, ''


def stop(tid, expected=None):
    require_ready()
    running, active = execution(tid)
    if not running or not active:
        return {'ok': False, 'error': '无法确认要停止的回合，请刷新后再试'}
    if expected is not None and active != expected:
        return {'ok': False, 'error': '当前回合已变化，未停止'}
    client().call('conversationCancel', [tid, active], timeout=20)
    return {'ok': True}


def is_running(tid):
    return execution(tid)[0]


def require_idle(tid, *, confirm_stop=False, timeout=12, expected=None):
    busy = is_running(tid)
    if busy is False:
        if expected is not None:
            raise ValueError('原回合已结束，未自动发送')
        return
    if busy is None:
        raise ValueError('暂时无法确认 WorkBuddy 状态，未发送')
    if not confirm_stop:
        raise ValueError('WorkBuddy 不支持原生引导，请先确认停止当前回合')
    try:
        result = stop(tid, expected=expected) if expected is not None else stop(tid)
    except Exception as exc:
        raise ValueError('未确认 WorkBuddy 已停止，未发送') from exc
    if not result.get('ok'):
        raise ValueError('停止 WorkBuddy 失败，未发送')
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_running(tid) is False:
            return
        time.sleep(0.4)
    raise ValueError('等待 WorkBuddy 停止超时，未发送')


def pin(tid, pinned=True):
    require_ready()
    tid = str(tid or '').strip()
    if not tid:
        raise WBError('unsupported', '缺少会话 ID')
    pinned = bool(pinned)
    client().call('conversationPin' if pinned else 'conversationUnpin', [tid], timeout=15)
    return {'ok': True, 'id': tid, 'pinned': pinned}


def archive(tid, archived=True):
    require_ready()
    tid = str(tid or '').strip()
    if not tid:
        raise WBError('unsupported', '缺少会话 ID')
    archived = bool(archived)
    client().call('conversationArchive' if archived else 'conversationUnarchive', [tid], timeout=15)
    return {'ok': True, 'id': tid, 'archived': archived}
