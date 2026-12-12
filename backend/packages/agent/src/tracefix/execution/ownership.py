"""Docker 资源的创建进程归属标记，供孤儿回收器判断创建者是否已经死亡。"""

import ctypes
import os
import socket
import sys

OWNER_LABEL = 'tracefix.owner'

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_ERROR_INVALID_PARAMETER = 87
_token_cache = None


def _hostname():
    """主机名参与 token 分隔，故把 '|' 替换掉。"""
    return socket.gethostname().replace('|', '_')


def _windows_start_token(pid):
    """Windows：OpenProcess + GetExitCodeProcess + GetProcessTimes；绝不使用 os.kill（会终止进程）。"""
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == _ERROR_INVALID_PARAMETER:
            return None
        # 拒绝访问及其他未知错误：进程大概率存在，只是取不到启动时间。
        return ''
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return ''
        if code.value != _STILL_ACTIVE:
            return None
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                        ctypes.byref(kernel), ctypes.byref(user)):
            return ''
        return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        kernel32.CloseHandle(handle)


def _linux_start_token(pid):
    """Linux：/proc/<pid>/stat 第 22 字段 starttime 加 boot_id，避免重启后 pid 复用误判。"""
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as stream:
            text = stream.read()
    except (FileNotFoundError, ProcessLookupError):
        return None
    except OSError:
        return ''
    # comm 字段可含空格和括号，必须从最后一个 ')' 之后解析；其后第 1 个字段是 state（总第 3 字段）。
    fields = text.rpartition(')')[2].split()
    if len(fields) < 20:
        return ''
    if fields[0] in {'Z', 'X'}:
        return None
    try:
        with open('/proc/sys/kernel/random/boot_id', encoding='utf-8') as stream:
            boot_id = stream.read().strip()
    except OSError:
        boot_id = ''
    return boot_id + ':' + fields[19]


def _posix_start_token(pid):
    """其他 POSIX：只能判断存在性，取不到启动时间。"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return ''
    return ''


def process_start_token(pid):
    """进程不存在返回 None；存在但无法取得启动时间返回 ''。"""
    if type(pid) is not int or pid <= 0:
        return None
    if sys.platform == 'win32':
        return _windows_start_token(pid)
    if sys.platform.startswith('linux') and os.path.isdir('/proc/self'):
        return _linux_start_token(pid)
    return _posix_start_token(pid)


def owner_token():
    """当前进程的归属 token：'<hostname>|<pid>|<start>'；按 pid 缓存以兼容 fork。"""
    global _token_cache
    pid = os.getpid()
    if _token_cache is None or _token_cache[0] != pid:
        _token_cache = (pid, f'{_hostname()}|{pid}|{process_start_token(pid) or ""}')
    return _token_cache[1]


def owner_label_args():
    """写入 docker create/run 的归属标签参数。"""
    return ['--label', OWNER_LABEL + '=' + owner_token()]


def owner_alive(token):
    """token 对应的创建进程是否仍存活；无法解析或不在本机时返回 None（无法判断）。"""
    parts = token.split('|') if isinstance(token, str) else []
    if len(parts) != 3 or parts[0] != _hostname():
        return None
    if not (parts[1].isascii() and parts[1].isdigit()) or int(parts[1]) <= 0:
        return None
    pid = int(parts[1])
    current = process_start_token(pid)
    if current is None:
        return False
    # 双方启动 token 都可得且不同，说明 pid 已被新进程复用。
    if parts[2] and current and parts[2] != current:
        return False
    return True
