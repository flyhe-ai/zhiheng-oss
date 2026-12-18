"""Local sources. Only committed blobs are visible for a Git source."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess

from .parsers import MAX_BYTES, SUPPORTED


@dataclass(frozen=True)
class Item:
    key: str
    raw: bytes
    version: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.raw).hexdigest()


def snapshot(source) -> list[Item]:
    """Return a complete, sorted snapshot. Never commit a partial scan."""
    try:
        root = _root(source)
        if source['kind'] == 'git':
            return _git_snapshot(root)
        return _local_snapshot(root, source['kind'])
    except OSError as exc:
        raise ValueError('来源不可读，请检查本地路径和权限。') from exc


def current_hash(source, key: str) -> str:
    """Recheck a single source key. Missing or unsafe keys fail closed."""
    root = _root(source)
    if not _eligible(key):
        raise ValueError('来源文件名或格式不支持。')
    if source['kind'] == 'git':
        items = _git_snapshot(root, key)
        if not items:
            raise FileNotFoundError(key)
        return items[0].checksum
    return _read_local(root, source['kind'], key).checksum


_MAX_FILES = 5000
_MAX_TOTAL = 128 * 1024 * 1024
_PRIVATE = re.compile(
    r'(?:^|[-_. ])(?:credentials?|secrets?|passwords?|passwd|api[-_]?keys?|'
    r'private[-_]?keys?|tokens?|id_rsa|id_ed25519|env|config|settings)(?:[-_. ]|$)', re.I)
_SKIP = {'node_modules', '__pycache__', 'venv', 'dist', 'build', 'vendor'}


# The service persists source bytes before parsing. Reject obvious credentials
# here and abort the whole scan so exclusions cannot imply a document deletion.
_CREDENTIAL = re.compile(
    rb'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|'
    rb'(?<![\w-])(?:api[_-]?key|access[_-]?token|client[_-]?secret|password|passwd)'
    rb'''["']?[ \t]*[:=][ \t]*["']?(?!\$\{)[^\s"',;{}]{6,}''', re.I)


def _item(key, raw, version=None):
    if _CREDENTIAL.search(raw):
        raise ValueError('疑似包含明文凭据，请先移除敏感内容。')
    return Item(key, raw, version or hashlib.sha256(raw).hexdigest())


def _safe_component(name):
    return (bool(name) and not name.startswith(('.', '~$')) and not name.endswith(('.', ' '))
            and not re.search(r'[\x00-\x1f\\:<>|"?*]', name)
            and not re.match(r'^(con|prn|aux|nul|com\d|lpt\d)(\.|$)', name, re.I)
            and name.casefold() not in _SKIP and not _PRIVATE.search(name))


def _eligible(key):
    return (all(_safe_component(p) for p in key.split('/'))
            and PurePosixPath(key).suffix.lower() in SUPPORTED)


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _root(source):
    raw = str(source['root'])
    if (source['kind'] not in ('file', 'directory', 'git') or not raw.strip()
            or raw.replace('\\', '/').startswith('//')):
        raise ValueError('请选择有效的本地来源。')
    root = Path(raw).expanduser().absolute()
    if '..' in root.parts or root == root.parent:
        raise ValueError('来源路径无效。')
    for path in (*reversed(root.parents), root):
        info = path.lstat()
        if _linked(info):
            raise ValueError('不支持符号链接或重解析点。')
    if not (stat.S_ISREG(info.st_mode) if source['kind'] == 'file' else stat.S_ISDIR(info.st_mode)):
        raise ValueError('来源类型与路径不匹配。')
    return root


def _read_local(root, kind, key):
    if not _eligible(key) or (kind == 'file' and key != root.name):
        raise ValueError('文件不在允许的采集范围内。')
    path = root if kind == 'file' else root / key
    for part in reversed(path.relative_to(root).parents):
        if _linked((root / part).lstat()):
            raise ValueError('目录链接不可读取。')
    before = path.lstat()
    if _linked(before) or not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
        raise ValueError('文件类型无效或超过 20MB。')
    with path.open('rb') as handle:
        if not os.path.samestat(before, os.fstat(handle.fileno())):
            raise ValueError('读取期间文件被替换。')
        raw = handle.read(MAX_BYTES + 1)
        after = os.fstat(handle.fileno())
    final = path.lstat()
    if (len(raw) != before.st_size or before.st_mtime_ns != after.st_mtime_ns
            or _linked(final) or not os.path.samestat(before, final)):
        raise ValueError('读取期间文件已变化。')
    return _item(key, raw)


def _local_snapshot(root, kind):
    if kind == 'file':
        return [_read_local(root, kind, root.name)]
    items, pending, total = [], [root], 0
    while pending:
        folder = pending.pop()
        if _linked(folder.lstat()):
            raise ValueError('扫描期间目录被替换。')
        for path in folder.iterdir():
            if not _safe_component(path.name):
                continue
            info = path.lstat()
            if _linked(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and path.suffix.lower() in SUPPORTED:
                total += info.st_size
                if len(items) >= _MAX_FILES or total > _MAX_TOTAL:
                    raise ValueError('来源文件数量或总大小超限。')
                items.append(_read_local(root, kind, path.relative_to(root).as_posix()))
    return sorted(items, key=lambda item: item.key)


def _git(root, *args, data=None):
    # Ignore caller overrides, never fetch missing objects or run checkout filters.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='', GIT_TERMINAL_PROMPT='0')
    try:
        return subprocess.run(
            ['git', '--no-pager', '--no-replace-objects', '-C', str(root), '--git-dir=.git',
             '--literal-pathspecs', *args],
            input=data or b'', stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=30, env=env).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError('无法读取本地 Git 提交，请检查仓库和 Git 环境。') from exc


def _git_snapshot(root, key=None):
    metadata = (root / '.git').lstat()
    if _linked(metadata) or not stat.S_ISDIR(metadata.st_mode):
        raise ValueError('仅支持带独立 .git 目录的本地仓库。')
    commit = _git(root, 'rev-parse', '--verify', 'HEAD^{commit}').strip()
    if not re.fullmatch(rb'(?:[0-9a-f]{40}|[0-9a-f]{64})', commit):
        raise ValueError('Git 提交标识无效。')
    version = commit.decode('ascii')
    tree = _git(root, 'ls-tree', '-r', '-l', '-z', version, '--', *([key] if key else []))
    selected, total = [], 0
    for record in tree.split(b'\0'):
        if not record:
            continue
        header, raw_key = record.split(b'\t', 1)
        mode, kind, oid, size = header.split()
        if mode not in (b'100644', b'100755') or kind != b'blob':
            continue
        path = raw_key.decode('utf-8')
        if (key is not None and key != path) or not _eligible(path):
            continue
        size = int(size)
        total += size
        if not (0 <= size <= MAX_BYTES) or total > _MAX_TOTAL or len(selected) >= _MAX_FILES:
            raise ValueError('Git 来源文件数量或大小超限。')
        selected.append((path, oid, size))
    if len({os.path.normcase(path) for path, _, _ in selected}) != len(selected):
        raise ValueError('Git 文件在本地存在同名冲突。')
    if not selected:
        return []
    content = _git(root, 'cat-file', '--batch',
                   data=b''.join(oid + b'\n' for _, oid, _ in selected))
    items, pos = [], 0
    for path, oid, size in selected:
        header = oid + b' blob ' + str(size).encode() + b'\n'
        start = pos + len(header)
        end = start + size
        if not content.startswith(header, pos) or content[end:end + 1] != b'\n':
            raise ValueError('Git 文件快照不完整。')
        items.append(_item(path, content[start:end], version))
        pos = end + 1
    if pos != len(content):
        raise ValueError('Git 快照大小不一致。')
    return sorted(items, key=lambda item: item.key)
