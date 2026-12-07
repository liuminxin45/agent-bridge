#!/usr/bin/env python3
"""WorkBuddy 本机桥接（移植自 ai-news-desk 的 workbuddy_rpc / workbuddy_ipc）。

职责：
  - 发现当前会话中唯一的 WorkBuddy 主进程（不采集命令行/环境/聊天内容）
  - 用 node 引导脚本短暂开 inspector，在 Electron 主进程装 named pipe bridge，随后关 inspector
  - 通过带随机 token 的 named pipe 调用白名单 SDK 方法
  - 提供 probe / 工作区 / 会话 / 历史 / 发送 的高层封装

安全边界：凭证只落本机 data/private/，不进网页或远端协议；方法名白名单；
写操作一旦开始发送，断线不自动重放（返回 uncertain）。
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import pathlib
import re
import secrets
import subprocess
import threading
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
CFG_PATH = HERE / "data" / "private" / "workbuddy-bridge.json"
CJS = HERE / "wb_bridge.cjs"

READS = {'probe', 'sdkShape', 'protocolCapabilities', 'projectList', 'conversationList',
         'conversationGet', 'conversationArtifacts', 'getAppVersion', 'authStatus',
         'conversationInspect', 'conversationConfig', 'conversationQueue', 'modelList'}
WRITES = {'conversationCreate', 'conversationPrompt', 'conversationCancel', 'conversationMarkRead',
          'conversationDeleteQueued', 'conversationSteer', 'conversationPause', 'conversationResume',
          'conversationSetConfig', 'conversationPin', 'conversationUnpin',
          'conversationArchive', 'conversationUnarchive'}
MAX_FRAME = 8 * 1024 * 1024

_ROOT_REQUIRED = {'projectList', 'conversationList', 'conversationGet',
                  'conversationCreate', 'conversationMarkRead', 'authStatus'}
_THREAD_REQUIRED = {'requestEntries', 'sendPrompt', 'getPendingInfo', 'queueItems', 'cancel'}
_BAD_GOAL = set()


class WBError(Exception):
    def __init__(self, code='unavailable', detail=''):
        self.code = code
        self.detail = detail
        super().__init__({
            'uncertain': 'WorkBuddy 已接收请求的结果不确定，请先核对原会话，勿重复发送',
            'not_running': '请先在此电脑打开并登录 WorkBuddy',
            'needs_login': '请在此电脑的 WorkBuddy 中登录账号',
            'protocol_incompatible': 'WorkBuddy 本机接口能力不完整，请重新打开客户端',
            'unavailable': 'WorkBuddy 本机连接暂不可用，请刷新客户端状态',
            'unsupported': '当前 WorkBuddy 版本不支持此操作',
            'not_installed': '未发现 WorkBuddy 安装',
        }.get(code, 'WorkBuddy 操作未完成，请回桌面查看') + ((' · ' + detail) if detail else ''))


# ---------------- 进程发现 ----------------

def install_path():
    """从注册表/常见路径找 WorkBuddy.exe（只返回路径，不采集其他信息）。"""
    if os.name == 'nt':
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for suffix in ('Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall',
                           'Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall'):
                try:
                    with winreg.OpenKey(hive, suffix) as root:
                        for i in range(winreg.QueryInfoKey(root)[0]):
                            try:
                                with winreg.OpenKey(root, winreg.EnumKey(root, i)) as key:
                                    display = str(winreg.QueryValueEx(key, 'DisplayName')[0])
                                    if not re.match(r'^WorkBuddy(?:\s|$)', display):
                                        continue
                                    icon = str(winreg.QueryValueEx(key, 'DisplayIcon')[0]).rsplit(',', 1)[0].strip('"')
                                    exe = pathlib.Path(icon)
                                    if exe.is_file() and exe.name.lower() == 'workbuddy.exe':
                                        return exe.resolve()
                            except OSError:
                                continue
                except OSError:
                    continue
    candidates = [pathlib.Path(os.environ.get('LOCALAPPDATA', str(pathlib.Path.home()))) / 'Programs/WorkBuddy/WorkBuddy.exe',
                  pathlib.Path('D:/Program Files/wb/WorkBuddy/WorkBuddy.exe')]
    return next((p.resolve() for p in candidates if p.is_file()), None)


def _is_matching_wb_exe(proc_path, install_exe):
    """检查进程可执行路径是否匹配 WorkBuddy 主程序或其 versions 子目录下的 WorkBuddy-app.exe。"""
    if not proc_path or not install_exe:
        return False
    try:
        proc_p = pathlib.Path(proc_path).resolve()
        inst_p = install_exe.resolve()
        if proc_p == inst_p:
            return True
        return proc_p.name.lower() in ('workbuddy.exe', 'workbuddy-app.exe') and proc_p.is_relative_to(inst_p.parent)
    except (OSError, ValueError):
        return False


def native_pid():
    """返回当前会话中唯一的 WorkBuddy 主进程 PID；未运行抛 WBError('not_running')，多匹配抛错。"""
    if os.name != 'nt':
        raise WBError('not_running')
    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wt.DWORD), ('cntUsage', wt.DWORD),
            ('th32ProcessID', wt.DWORD), ('th32DefaultHeapID', ctypes.c_void_p),
            ('th32ModuleID', wt.DWORD), ('cntThreads', wt.DWORD),
            ('th32ParentProcessID', wt.DWORD), ('pcPriClassBase', wt.LONG),
            ('dwFlags', wt.DWORD), ('szExeFile', wt.WCHAR * 260),
        ]

    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32FirstW.restype = wt.BOOL
    k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.restype = wt.BOOL
    k32.ProcessIdToSessionId.argtypes = [wt.DWORD, ctypes.POINTER(wt.DWORD)]
    k32.ProcessIdToSessionId.restype = wt.BOOL
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    k32.QueryFullProcessImageNameW.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL

    my_sess = wt.DWORD()
    if not k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(my_sess)):
        raise WBError('unavailable')
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        raise WBError('unavailable')
    procs = []
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        if k32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                exe_name = pe.szExeFile.lower()
                if exe_name in ('workbuddy.exe', 'workbuddy-app.exe'):
                    sess = wt.DWORD()
                    if k32.ProcessIdToSessionId(pe.th32ProcessID, ctypes.byref(sess)) and sess.value == my_sess.value:
                        path = ''
                        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pe.th32ProcessID)
                        if h:
                            try:
                                buf = ctypes.create_unicode_buffer(1024)
                                sz = wt.DWORD(len(buf))
                                if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                                    path = buf.value
                            finally:
                                k32.CloseHandle(h)
                        procs.append((int(pe.th32ProcessID), int(pe.th32ParentProcessID), path, exe_name))
                if not k32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        k32.CloseHandle(snap)

    exe = install_path()
    matched = [(pid, ppid, path, name) for pid, ppid, path, name in procs if exe and path and _is_matching_wb_exe(path, exe)]
    if any(name == 'workbuddy-app.exe' for _, _, _, name in matched):
        target = [x for x in matched if x[3] == 'workbuddy-app.exe']
    else:
        target = matched
    ids = {pid for pid, _, _, _ in target}
    roots = [pid for pid, ppid, _, _ in target if ppid not in ids]
    if not roots:
        raise WBError('not_running')
    if len(roots) != 1:
        raise WBError('unavailable', '发现多个 WorkBuddy 主进程，拒绝连接')
    return roots[0]


def find_node():
    """找可用的 node.exe：优先 WorkBuddy 内置/WorkBuddy 目录，再 PATH。"""
    candidates = [
        pathlib.Path(os.environ.get('LOCALAPPDATA', '')) / 'WorkBuddy/binaries/node/node.exe',
    ]
    # 动态查找 ~/.workbuddy/binaries/node/versions/*/node.exe（取最新）
    home = pathlib.Path(os.environ.get('USERPROFILE', str(pathlib.Path.home())))
    vers = sorted((home / '.workbuddy/binaries/node/versions').glob('*/node.exe'), reverse=True)
    candidates = vers + candidates
    for c in candidates:
        if c.is_file():
            return str(c)
    import shutil
    return shutil.which('node')


# ---------------- named pipe ----------------

class Pipe:
    def __init__(self, path):
        if os.name != 'nt' or not re.fullmatch(r'\\\\\.\\pipe\\ai-desk-wb-[a-f0-9]{32}', path):
            raise WBError('unavailable')
        import msvcrt
        try:
            self.file = open(path, 'r+b', buffering=0)
        except OSError:
            raise WBError('not_running') from None
        self.handle = msvcrt.get_osfhandle(self.file.fileno())
        self.buffer = b''

    def send(self, value):
        data = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode() + b'\n'
        if len(data) > MAX_FRAME:
            raise WBError('unsupported')
        while data:
            n = self.file.write(data)
            if not n:
                raise OSError('pipe closed')
            data = data[n:]

    def receive(self, timeout=25):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if b'\n' in self.buffer:
                line, self.buffer = self.buffer.split(b'\n', 1)
                return json.loads(line)
            available = ctypes.c_ulong()
            if not ctypes.windll.kernel32.PeekNamedPipe(ctypes.c_void_p(self.handle), None, 0, None, ctypes.byref(available), None):
                raise OSError('pipe closed')
            if available.value:
                self.buffer += self.file.read(min(available.value, MAX_FRAME + 1))
                if len(self.buffer) > MAX_FRAME:
                    raise WBError('unsupported')
            else:
                time.sleep(.01)
        raise TimeoutError('pipe timeout')

    def close(self):
        try:
            self.file.close()
        except Exception:
            pass


# ---------------- 高层客户端 ----------------

class Client:
    def __init__(self, node=None):
        self.node = node
        self.lock = threading.RLock()

    def _load_cfg(self):
        try:
            data = json.loads(CFG_PATH.read_text(encoding='utf-8'))
            if not isinstance(data.get('pid'), int) or not re.fullmatch(r'[-_A-Za-z0-9]{64}', data.get('token', '')):
                return None
            return data
        except Exception:
            return None

    def _save_cfg(self, cfg):
        CFG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CFG_PATH.with_suffix('.tmp')
        tmp.write_text(json.dumps(cfg), encoding='utf-8')
        os.replace(tmp, CFG_PATH)
        try:  # 仅当前用户可读写
            import stat
            CFG_PATH.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except Exception:
            pass

    def _bootstrap(self, pid):
        cfg = {'pid': pid,
               'pipe': r'\\.\pipe\ai-desk-wb-' + uuid.uuid4().hex,
               'token': secrets.token_urlsafe(48)}
        node = self.node or find_node()
        if not node:
            raise WBError('unavailable', '未找到 node.exe')
        r = subprocess.run([node, str(CJS)], input=json.dumps(cfg), capture_output=True,
                           text=True, encoding='utf-8', timeout=30,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if r.returncode:
            raise WBError('unavailable', (r.stderr or '').strip()[:120])
        info = json.loads(r.stdout.strip().splitlines()[-1])
        if info.get('pid') != pid or not info.get('ok'):
            raise WBError('unavailable')
        self._save_cfg(cfg)
        return cfg

    def _open(self, cfg):
        p = Pipe(cfg['pipe'])
        try:
            p.send({'token': cfg['token']})
            hello = p.receive(5)
            if hello.get('ok') is not True or hello.get('bridgeVersion') != 6:
                raise WBError('unavailable')
            return p
        except BaseException:
            p.close()
            raise

    def call(self, method, args=None, timeout=25):
        if method not in READS | WRITES:
            raise WBError('unsupported')
        with self.lock:
            pipe = None
            sent = False
            try:
                cfg = None
                failed_pid = None
                try:
                    cfg = self._load_cfg()
                    if not cfg:
                        raise WBError('unavailable')
                    pipe = self._open(cfg)
                except Exception:
                    failed_pid = cfg.get('pid') if cfg else None
                    pid = native_pid()
                    cfg = self._load_cfg()
                    reuse = bool(cfg and cfg.get('pid') == pid and failed_pid != pid)
                    cfg = cfg if reuse else self._bootstrap(pid)
                    pipe = self._open(cfg)
                rid = uuid.uuid4().hex
                sent = True  # 写操作一旦发出，断线不重放
                pipe.send({'id': rid, 'method': method, 'args': args or []})
                result = pipe.receive(timeout)
                if result.get('id') != rid:
                    raise WBError('unavailable')
                if result.get('error'):
                    err = result['error']
                    if err == 'method_unavailable':
                        raise WBError('unsupported')
                    raise WBError('unavailable', err[:120])
                return result.get('result')
            except WBError:
                raise
            except Exception:
                raise WBError('uncertain' if sent and method in WRITES else 'unavailable') from None
            finally:
                if pipe:
                    pipe.close()

    # ---- 高层能力 ----

    def probe(self):
        """返回统一状态对象。"""
        try:
            if not install_path():
                return {'state': 'not_installed', 'installed': False, 'running': False,
                        'authenticated': False, 'version': '', 'capabilities': [], 'detail': 'not_installed'}
            version = str(self.call('getAppVersion', timeout=8))
        except WBError as e:
            if e.code == 'not_running':
                return {'state': 'not_running', 'installed': True, 'running': False,
                        'authenticated': False, 'version': '', 'capabilities': [], 'detail': 'not_running'}
            return {'state': 'unavailable', 'installed': True, 'running': e.code != 'not_installed',
                    'authenticated': False, 'version': '', 'capabilities': [], 'detail': str(e)[:120]}
        except Exception as e:
            return {'state': 'unavailable', 'installed': True, 'running': False,
                    'authenticated': False, 'version': '', 'capabilities': [], 'detail': str(e)[:120]}
        try:
            report = self.call('protocolCapabilities', timeout=10)
            root = report.get('root') or {}
            if report.get('protocol') != 1 or any(root.get(k) is not True for k in _ROOT_REQUIRED):
                return {'state': 'unavailable', 'installed': True, 'running': True,
                        'authenticated': False, 'version': version, 'capabilities': [],
                        'detail': 'protocol_incompatible', 'missing': sorted(k for k in _ROOT_REQUIRED if root.get(k) is not True)}
        except Exception as e:
            return {'state': 'unavailable', 'installed': True, 'running': True,
                    'authenticated': False, 'version': version, 'capabilities': [], 'detail': str(e)}
        try:
            auth = self.call('authStatus', timeout=10)
            if not auth.get('authenticated'):
                return {'state': 'needs_login', 'installed': True, 'running': True,
                        'authenticated': False, 'version': version, 'capabilities': [], 'detail': 'needs_login'}
        except Exception:
            return {'state': 'needs_login', 'installed': True, 'running': True,
                    'authenticated': False, 'version': version, 'capabilities': [], 'detail': 'needs_login'}
        try:
            self.call('conversationList', [{'transport': 'local', 'page': 1, 'size': 1}], timeout=12)
        except Exception:
            return {'state': 'unavailable', 'installed': True, 'running': True,
                    'authenticated': True, 'version': version, 'capabilities': [], 'detail': 'list_failed'}
        return {'state': 'ready', 'installed': True, 'running': True, 'authenticated': True,
                'version': version, 'capabilities': sorted(_ROOT_REQUIRED), 'detail': ''}

    def require_thread_protocol(self, tid):
        report = self.call('protocolCapabilities', [tid], timeout=12)
        conv = report.get('conversation') or {}
        missing = sorted(k for k in _THREAD_REQUIRED if conv.get(k) is not True)
        if missing:
            raise WBError('protocol_incompatible', '会话能力缺失: ' + ','.join(missing))
        return report


_CLIENT = None
_CLIENT_LOCK = threading.Lock()


def client():
    global _CLIENT
    if _CLIENT is None:
        with _CLIENT_LOCK:
            if _CLIENT is None:
                _CLIENT = Client()
    return _CLIENT
