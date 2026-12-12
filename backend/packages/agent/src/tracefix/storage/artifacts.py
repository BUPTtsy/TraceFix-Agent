"""Readable, integrity-checked artifacts. No arbitrary-path read API."""
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

from tracefix.runtime.contracts import digest

ANSI = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]")
SECRET = re.compile(r'''(?P<key>"[^"\\\r\n]+"|'[^'\\\r\n]+'|(?<![\w.-])[\w.-]+)\s*[:=]\s*''')
SECRET_VALUE = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,"'}]+''')
BEARER = re.compile(r'(?i)bearer\s+')
KEY_TOKEN = re.compile(r'\bsk-[A-Za-z0-9_-]{20,}\b')
REDACTED = '[REDACTED]'
SECRET_KEYS = ('token', 'secret', 'secretkey', 'password', 'passwd', 'apikey', 'privatekey',
               'credential', 'credentials', 'authorization', 'bearer', 'cookie')

# owner_token 用于租约校验，token 计数用于预算与压缩统计，必须保留原值。
PLAINTEXT_KEYS = frozenset(key.replace('_', '') for key in (
    'owner_token', 'tokens', 'total_tokens', 'input_tokens', 'output_tokens', 'prompt_tokens',
    'completion_tokens', 'max_tokens', 'max_output_tokens', 'tokens_before', 'tokens_after',
    'request_tokens', 'latest_user_message_tokens', 'user_message_tokens'))


def secret_key(key) -> bool:
    normalized = re.sub(r'[\W_]+', '', str(key).lower())
    return normalized not in PLAINTEXT_KEYS and normalized.endswith(SECRET_KEYS)


def sanitize(text: str) -> str:
    text = ANSI.sub("", text)
    text = "".join(c for c in text if c in "\n\t" or ord(c) >= 32 and ord(c) != 127)
    parts = []
    cursor = offset = 0
    while field := SECRET.search(text, offset):
        offset = field.end()
        key = field['key']
        if not secret_key(key):
            continue
        if key.strip('"\'').lower().endswith('authorization') and (bearer := BEARER.match(text, offset)):
            offset = bearer.end()
        value = SECRET_VALUE.match(text, offset)
        if value is None:
            continue
        quote = text[offset] if text[offset] in '"\'' else ''
        parts.extend((text[cursor:offset], quote, REDACTED, quote))
        cursor = offset = value.end()
    parts.append(text[cursor:])
    return KEY_TOKEN.sub(REDACTED, ''.join(parts))


def _redact_sensitive(value):
    return value if value is None or isinstance(value, (bool, int, float)) else REDACTED


def redact(value):
    result = [None]
    stack = [(value, result, 0)]
    copies = {}
    while stack:
        current, parent, slot = stack.pop()
        if not isinstance(current, (dict, list, tuple)):
            parent[slot] = sanitize(current) if isinstance(current, str) else current
            continue
        if id(current) in copies:
            parent[slot] = copies[id(current)]
            continue
        if isinstance(current, dict):
            output = current.copy()
            sensitive = any(isinstance(name, str) and secret_key(name)
                            for name in (current.get('name'), current.get('key')))
            for key, item in current.items():
                if secret_key(key) or (key == 'value' and sensitive):
                    output[key] = _redact_sensitive(item)
                else:
                    stack.append((item, output, key))
        else:
            output = list(current)
            sensitive = len(current) == 2 and isinstance(current[0], str) and secret_key(current[0])
            for index, item in enumerate(current):
                if index == 1 and sensitive:
                    output[index] = _redact_sensitive(item)
                else:
                    stack.append((item, output, index))
        parent[slot] = copies[id(current)] = output
    return result[0]


# 事件 payload 中单个字符串的上限：完整错误/输出已另存为证据（error_ref 等）或保存在 RunState，
# 事件只需摘要；否则单条错误详情可达数 MiB，使"完整事件数据"膨胀到控制台无法读取。
MAX_EVENT_STRING_CHARS = 256 * 1024
EVENT_TRUNCATION_MARKER = '…[事件内联内容已截断，原长度 {length} 字符]'


def bound_event_payload(value):
    """递归截断事件 payload 中的超长字符串，其余结构原样保留。"""
    if isinstance(value, str):
        if len(value) <= MAX_EVENT_STRING_CHARS:
            return value
        return value[:MAX_EVENT_STRING_CHARS] + EVENT_TRUNCATION_MARKER.format(length=len(value))
    if isinstance(value, dict):
        return {key: bound_event_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [bound_event_payload(item) for item in value]
    return value


class Artifacts:
    def __init__(self, root: Path, notify=None):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.notify = notify
        self._lock = threading.RLock()

    def _notify(self, scope, run, ref, reason):
        if self.notify:
            try:
                self.notify({'scope': scope, 'run': run, 'ref': ref, 'reason': reason})
            except Exception:
                pass

    def _damage(self, scope, run, ref) -> str | None:
        """副本不可复用的原因，完好则为 None。"""
        try:
            self.read(scope, run, ref)
        except PermissionError:
            return '证据路径不可信'
        except FileNotFoundError:
            return '证据文件缺失'
        except ValueError:
            return '证据校验和不匹配'
        except OSError:
            return '证据文件不可读'
        return None

    def _path(self, scope: str, run: str, ref: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", scope) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run):
            raise PermissionError("证据归属无效")
        if not re.fullmatch(r"(?:[a-f0-9]{64}|[0-9]{4,}_[A-Za-z0-9_\-\u4e00-\u9fff]{1,100})\.(json|txt|png|html|diff)", ref):
            raise PermissionError("证据引用无效")
        p = self.root / scope / run / ref
        if not p.resolve().is_relative_to(self.root / scope / run) or p.is_symlink():
            raise PermissionError("证据路径通过符号链接逃逸")
        return p

    def _index_path(self, scope, run):
        path = self._path(scope, run, '0000_索引.json').with_name('文件索引.json')
        if path.is_symlink():
            raise PermissionError('文件索引不能是符号链接')
        return path

    def _index(self, scope, run):
        path = self._index_path(scope, run)
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}

    def _write(self, path, raw):
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
            try:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                handle.close()
                temporary.unlink(missing_ok=True)
                raise
        try:
            for attempt in range(4):
                try:
                    os.replace(temporary, path)
                    break
                except OSError as error:
                    if sys.platform != 'win32' or getattr(error, 'winerror', None) not in {5, 32, 33} or attempt == 3:
                        raise
                    time.sleep(0.02 * 2 ** attempt)
        finally:
            temporary.unlink(missing_ok=True)

    def put(self, scope: str, run: str, value, ext: str = "json", *, label: str | None = None) -> str:
        label = label or {'json': '数据记录', 'txt': '文本记录', 'png': '页面截图',
                          'html': '修复报告', 'diff': '补丁差异'}.get(ext, '记录')
        if not re.fullmatch(r'[A-Za-z0-9_\-\u4e00-\u9fff]{1,100}', label):
            raise ValueError('文件用途只能包含中文、字母、数字、下划线和短横线')
        self._path(scope, run, f'0000_{label}.{ext}')
        if ext == "json":
            raw = json.dumps(redact(value), ensure_ascii=False, indent=2, default=str).encode('utf-8')
        elif isinstance(value, bytes):
            raw = value
        else:
            raw = sanitize(str(value)).encode()
        checksum = digest(raw)
        with self._lock:
            index = self._index(scope, run)
            for ref, entry in index.items():
                if entry['SHA256'] == checksum and entry['用途'] == label and ref.endswith('.'+ext):
                    # 旧副本损坏或丢失时不能去重复用，继续找完好副本，否则另写一份新证据
                    reason = self._damage(scope, run, ref)
                    if reason is None:
                        return ref
                    self._notify(scope, run, ref, reason)
            sequence = max((int(ref.split('_', 1)[0]) for ref in index), default=0) + 1
            while True:
                ref = f'{sequence:04d}_{label}.{ext}'
                path = self._path(scope, run, ref)
                if not path.exists():
                    break
                sequence += 1
            path.parent.mkdir(parents=True, exist_ok=True)
            self._write(path, raw)
            index[ref] = {'用途': label, 'SHA256': checksum, '字节数': len(raw)}
            self._write(self._index_path(scope, run),
                        json.dumps(index, ensure_ascii=False, indent=2).encode('utf-8'))
            return ref

    def trace_position(self, scope, run):
        with self._lock:
            index = self._index(scope, run)
            segments = [ref for ref, entry in index.items() if entry['用途'].endswith('_阶段轨迹')]
            return self.json(scope, run, segments[-1])['end_seq'] if segments else 0

    def append_trace(self, event):
        from tracefix.storage.presentation import label

        event = redact(event)
        scope, run, sequence = event['scope_id'], event['run_id'], event['seq']
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1:
            raise ValueError('阶段轨迹事件序号无效')
        with self._lock:
            index = self._index(scope, run)
            references = [ref for ref, entry in index.items() if entry['用途'].endswith('_阶段轨迹')]
            reference = references[-1] if references else None
            segment = self.json(scope, run, reference) if reference else None
            position = segment['end_seq'] if segment else 0
            if sequence <= position:
                for previous_ref in reversed(references):
                    previous = self.json(scope, run, previous_ref)
                    if previous['start_seq'] <= sequence <= previous['end_seq']:
                        if previous['events'][sequence - previous['start_seq']] == event:
                            return previous_ref
                        raise ValueError('阶段轨迹事件内容冲突')
                raise ValueError('阶段轨迹事件序号冲突')
            if sequence != position + 1:
                raise ValueError('阶段轨迹事件序号不连续')
            if segment is None or segment['phase'] != event['phase']:
                return self.put(scope, run, {'phase': event['phase'], 'start_seq': sequence,
                    'end_seq': sequence, 'events': [event]}, label=label(event['phase']) + '_阶段轨迹')
            segment['events'].append(event)
            segment['end_seq'] = sequence
            raw = json.dumps(segment, ensure_ascii=False, indent=2, default=str).encode('utf-8')
            self._write(self._path(scope, run, reference), raw)
            index[reference].update(SHA256=digest(raw), **{'字节数': len(raw)})
            self._write(self._index_path(scope, run), json.dumps(index, ensure_ascii=False, indent=2).encode('utf-8'))
            return reference

    def read(self, scope: str, run: str, ref: str) -> bytes:
        raw = self._path(scope, run, ref).read_bytes()
        expected = ref.split('.')[0] if re.fullmatch(r'[a-f0-9]{64}\.[a-z]+', ref) else self._index(scope, run).get(ref, {}).get('SHA256')
        if digest(raw) != expected:
            raise ValueError("证据完整性校验失败")
        return raw

    def json(self, scope: str, run: str, ref: str):
        return json.loads(self.read(scope, run, ref))

    def exists(self, scope: str, run: str, ref: str) -> bool:
        return self._damage(scope, run, ref) is None
