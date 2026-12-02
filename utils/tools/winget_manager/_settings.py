"""winget user settings.json (JSON with comments): read / change network.downloader, and revert.

Downloader values (https://aka.ms/winget-settings): 'default' (= Delivery Optimization), 'do'
(Delivery Optimization) or 'wininet' (the standard Windows Internet API). WinINet helps where Delivery
Optimization is blocked or slow (e.g. some corporate networks / proxies). winget reads the file on every run.

The first change saves the original file to BACKUP_DIR; revert_settings() writes it back byte-identical
(comments and all) and deletes the backup. Edits are made in the text, so comments and layout are kept.
"""
import hashlib
import json
import os
import re

SETTINGS_PATH = os.path.expandvars(
    r'%LOCALAPPDATA%\Packages\Microsoft.DesktopAppInstaller_8wekyb3d8bbwe\LocalState\settings.json')
BACKUP_DIR = os.path.expandvars(r'%LOCALAPPDATA%\winget_manager')
DOWNLOADERS = ('default', 'do', 'wininet')


class SettingsError(RuntimeError):
    pass


def _paths(path: str) -> tuple[str, str]:
    """(backup file, sha256 file of what this tool last wrote) for settings file `path`."""
    tag = 'settings.json' if os.path.normcase(path) == os.path.normcase(SETTINGS_PATH) else \
        'settings_' + hashlib.sha1(os.path.normcase(os.path.abspath(path)).encode()).hexdigest()[:8] + '.json'
    base = os.path.join(BACKUP_DIR, tag)
    return base + '.bak', base + '.written.sha256'


def _blank_comments(text: str) -> str:
    """`text` with // and /* */ comments replaced by spaces (same length, so positions still match the original)."""
    out, i, n = list(text), 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == '\\' else 1
            i += 1
        elif text.startswith('//', i):
            j = text.find('\n', i)
            j = n if j < 0 else j
            out[i:j] = ' ' * (j - i)
            i = j
        elif text.startswith('/*', i):
            j = text.find('*/', i + 2)
            j = n if j < 0 else j + 2
            out[i:j] = [ch if ch in '\r\n' else ' ' for ch in text[i:j]]
            i = j
        else:
            i += 1
    return ''.join(out)


def parse(text: str) -> dict:
    """Parse winget's JSON-with-comments (comments and trailing commas allowed)."""
    code = re.sub(r',(\s*[}\]])', r'\1', _blank_comments(text))
    if not code.strip():
        return {}
    try:
        data = json.loads(code)
    except json.JSONDecodeError as e:
        raise SettingsError(f'{SETTINGS_PATH} is not valid JSON(C): {e}') from None
    if not isinstance(data, dict):
        raise SettingsError('settings.json: the top level is not an object')
    return data


_BOM = b'\xef\xbb\xbf'


def _read_bytes(path: str) -> bytes:
    try:
        with open(path, 'rb') as f:
            return f.read()
    except FileNotFoundError:
        return b''


def _read(path: str) -> str:
    return _read_bytes(path).removeprefix(_BOM).decode('utf-8')


def _write_bytes(path: str, data: bytes):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'wb') as f:
        f.write(data)
    os.replace(tmp, path)


def get_downloader(path: str = SETTINGS_PATH) -> str:
    """network.downloader in settings.json; 'default' when not set."""
    net = parse(_read(path)).get('network')
    return str(net.get('downloader', 'default')) if isinstance(net, dict) else 'default'


def has_backup(path: str = SETTINGS_PATH) -> bool:
    return os.path.isfile(_paths(path)[0])


def _set_text(text: str, value: str) -> str:
    """`text` with network.downloader set to `value`, editing only that spot."""
    code = _blank_comments(text)
    nl = '\r\n' if '\r\n' in text else '\n'
    v = json.dumps(value)
    data = parse(text)
    net = data.get('network')
    if isinstance(net, dict) and 'downloader' in net:
        # the "downloader" key inside the "network" object (searched in the comment-free text)
        m_net = re.search(r'"network"\s*:\s*\{', code)
        m = re.compile(r'("downloader"\s*:\s*)"(?:[^"\\]|\\.)*"').search(code, m_net.end()) if m_net else None
        if not m:
            raise SettingsError('could not locate "downloader" in settings.json - edit it by hand')
        return text[:m.start()] + m.group(1) + v + text[m.end():]
    if net is not None and not isinstance(net, dict):
        raise SettingsError('settings.json: "network" is not an object - edit it by hand')
    if isinstance(net, dict):
        m = re.search(r'"network"\s*:\s*\{', code)
        empty = not net
        ins = f'{nl}        "downloader": {v}' + ('' if empty else ',')
        return text[:m.end()] + ins + text[m.end():]
    m = re.search(r'\{', code)
    if not m:                      # empty file
        return '{' + nl + f'    "network": {{{nl}        "downloader": {v}{nl}    }}{nl}}}{nl}'
    ins = f'{nl}    "network": {{{nl}        "downloader": {v}{nl}    }}' + ('' if not data else ',')
    return text[:m.end()] + ins + text[m.end():]


def set_downloader(value: str = 'wininet', path: str = SETTINGS_PATH) -> str:
    """Set network.downloader; returns the previous value. Backs up the original file on the first change."""
    if value not in DOWNLOADERS:
        raise ValueError(f'downloader must be one of {DOWNLOADERS}, got {value!r}')
    raw = _read_bytes(path)
    text = raw.removeprefix(_BOM).decode('utf-8')
    old = get_downloader(path)
    net = parse(text).get('network')
    if isinstance(net, dict) and net.get('downloader') == value:
        return old
    new_text = _set_text(text, value)
    if parse(new_text).get('network', {}).get('downloader') != value:
        raise SettingsError('the edited settings.json did not read back as expected - nothing written')
    new = (_BOM if raw.startswith(_BOM) else b'') + new_text.encode('utf-8')
    bak, sha = _paths(path)
    if not os.path.isfile(bak):          # keep the very first original across repeated changes
        _write_bytes(bak, raw)           # empty when settings.json did not exist: revert then deletes it
    _write_bytes(path, new)
    with open(sha, 'w') as f:
        f.write(hashlib.sha256(new).hexdigest())
    return old


def revert_settings(path: str = SETTINGS_PATH, force: bool = False) -> str:
    """Write the original settings.json (saved by the first set_downloader) back and delete the backup.

    Raises SettingsError if the file was changed since this tool last wrote it (by hand or by winget),
    since reverting would drop that change; force=True reverts anyway. Returns the restored downloader value.
    """
    bak, sha = _paths(path)
    if not os.path.isfile(bak):
        raise SettingsError('nothing to revert: no backup (settings.json was not changed by this tool)')
    if not force and os.path.isfile(sha):
        with open(sha) as f:
            expected = f.read().strip()
        if hashlib.sha256(_read_bytes(path)).hexdigest() != expected:
            raise SettingsError('settings.json was changed since this tool wrote it; reverting would drop that '
                                'change (use force to revert anyway)')
    original = _read_bytes(bak)
    if original:
        _write_bytes(path, original)
    elif os.path.isfile(path):
        os.remove(path)
    os.remove(bak)
    if os.path.isfile(sha):
        os.remove(sha)
    return get_downloader(path)
