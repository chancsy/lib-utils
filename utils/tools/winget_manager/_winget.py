"""Run winget.exe and parse its table output (winget has no JSON output for list / search)."""
import re
import subprocess
import unicodedata
from dataclasses import dataclass
from typing import Callable

WINGET = 'winget'
_QUIET = ['--disable-interactivity', '--accept-source-agreements']
_ANSI = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')   # CSI and OSC (taskbar progress)
_SPINNER = {'', '-', '\\', '|', '/'}

LineFn = Callable[[str], None]


class WingetError(RuntimeError):
    def __init__(self, msg: str, code: int | None = None, output: str = '', reason: str = ''):
        super().__init__(msg)
        self.code = code
        self.output = output
        self.reason = reason or msg      # winget's last output line(s), without the 'winget x failed' prefix

    @property
    def short(self) -> str:
        """e.g. '0x80190193: Forbidden (403).'"""
        if self.code is None:
            return self.reason
        h = _hex(self.code)
        r = self.reason[len(h):].lstrip(' :') if self.reason.upper().startswith(h) else self.reason  # winget's own '0x... : text'
        return f'{h}: {r}'


@dataclass
class SearchResult:
    name: str
    id: str
    version: str
    match: str = ''
    source: str = ''


def _hex(code: int) -> str:
    return f'0x{code & 0xFFFFFFFF:08X}'


def _clean(s: str) -> str:
    return _ANSI.sub('', s).rstrip()


def run(args: list[str], on_line: LineFn | None = None, on_progress: LineFn | None = None,
        check: bool = True) -> tuple[int, list[str]]:
    """Run winget with `args`; returns (exit code, output lines).

    Output is streamed: each finished line goes to on_line; text overwritten in place with \\r (download
    progress bars, spinners) goes to on_progress and is not kept in the returned lines.
    check: raise WingetError on a non-zero exit code, with the last output lines in the message.
    """
    try:
        p = subprocess.Popen([WINGET, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    except FileNotFoundError:
        raise WingetError('winget.exe not found - install "App Installer" from the Microsoft Store.') from None
    except OSError as e:
        # seen right after upgrading App Installer (winget itself), until Windows re-registers winget.exe
        raise WingetError(f'could not start winget.exe ({e}). Just after updating App Installer, winget can be '
                          'unavailable for a minute or so - try Reload shortly.') from None
    lines, cur, cr = [], bytearray(), False

    def flush(as_line: bool):
        text = _clean(cur.decode('utf-8', 'replace'))
        cur.clear()
        if as_line:
            lines.append(text)
            if on_line:
                on_line(text)
        elif on_progress and text.strip() not in _SPINNER:
            on_progress(text.strip())

    while chunk := p.stdout.read1(4096):
        for b in chunk:
            if cr:                      # a lone \r overwrites the line; \r\n ends it
                cr = False
                if b == 0x0A:
                    flush(True)
                    continue
                flush(False)
            if b == 0x0D:
                cr = True
            elif b == 0x0A:
                flush(True)
            else:
                cur.append(b)
    if cur:
        flush(True)
    code = p.wait()
    if check and code != 0:
        # the output was already shown line by line when on_line is given: just the last line (the reason) then
        tail = [l.strip() for l in lines if l.strip() and l.strip() not in _SPINNER][-1 if on_line else -4:]
        reason = ' | '.join(tail) or 'no output'
        raise WingetError(f'winget {args[0]} failed ({_hex(code)}): {reason}', code, '\n'.join(lines), reason)
    return code, lines


# ── table parsing ─────────────────────────────────────────────────────────────
def _width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1


def _slice(line: str, start: int, end: int | None) -> str:
    """Characters of `line` between display columns start and end (winget pads by display width)."""
    out, col = [], 0
    for ch in line:
        if end is not None and col >= end:
            break
        if col >= start:
            out.append(ch)
        col += _width(ch)
    return ''.join(out).strip()


def parse_table(lines: list[str]) -> list[dict[str, str]]:
    """Rows of the first table in winget output: the header line above a '-----' line; ends at a blank line."""
    for i, line in enumerate(lines):
        s = line.strip()
        if i and s and set(s) == {'-'}:
            header = lines[i - 1]
            break
    else:
        return []
    cols = [(m.group(), m.start()) for m in re.finditer(r'\S+', header)]
    rows = []
    for line in lines[i + 1:]:
        if not line.strip():
            break
        row = {name: _slice(line, start, cols[j + 1][1] if j + 1 < len(cols) else None)
               for j, (name, start) in enumerate(cols)}
        rows.append(row)
    return rows


# ── commands ──────────────────────────────────────────────────────────────────
def list_raw(on_progress: LineFn | None = None) -> list[dict[str, str]]:
    """`winget list` rows: Name, Id, Version, Available (only when an upgrade exists), Source."""
    code, lines = run(['list', *_QUIET], on_progress=on_progress, check=False)
    rows = parse_table(lines)
    if code != 0 and not rows:
        raise WingetError(f'winget list failed ({_hex(code)}): ' + ' | '.join(l for l in lines if l.strip())[-300:], code)
    return rows


def search(query: str, source: str | None = 'winget', count: int = 100,
           on_progress: LineFn | None = None) -> list[SearchResult]:
    """`winget search` by name, id, moniker, tag or command. source=None searches every configured source."""
    if not query.strip():
        raise ValueError('Type something to search for.')
    args = ['search', query.strip(), '--count', str(count), *_QUIET]
    if source:
        args += ['--source', source]
    code, lines = run(args, on_progress=on_progress, check=False)
    rows = parse_table(lines)
    if code != 0 and not rows:
        if any('No package found' in l for l in lines):
            return []
        raise WingetError(f'winget search failed ({_hex(code)}): ' + ' | '.join(l for l in lines if l.strip())[-300:], code)
    return [SearchResult(r.get('Name', ''), r.get('Id', ''), r.get('Version', ''), r.get('Match', ''),
                         r.get('Source', source or '')) for r in rows]


def _target(pkg_id: str, version: str | None, source: str | None) -> list[str]:
    args = ['--id', pkg_id, '--exact']
    if version:
        args += ['--version', version]
    if source:
        args += ['--source', source]
    return args


def install(pkg_id: str, source: str | None = 'winget', version: str | None = None, scope: str | None = None,
            on_line: LineFn | None = None, on_progress: LineFn | None = None) -> list[str]:
    """`winget install --id <pkg_id> --exact`; scope: None (installer default), 'user' or 'machine'."""
    args = ['install', *_target(pkg_id, version, source), '--accept-package-agreements', *_QUIET]
    if scope:
        args += ['--scope', scope]
    return run(args, on_line, on_progress)[1]


def upgrade(pkg_id: str, source: str | None = None, on_line: LineFn | None = None,
            on_progress: LineFn | None = None) -> list[str]:
    """`winget upgrade --id <pkg_id> --exact` to the latest available version."""
    args = ['upgrade', *_target(pkg_id, None, source), '--accept-package-agreements', *_QUIET]
    return run(args, on_line, on_progress)[1]


def uninstall(pkg_id: str, version: str | None = None, on_line: LineFn | None = None,
              on_progress: LineFn | None = None) -> list[str]:
    """`winget uninstall --id <pkg_id> --exact`. Pass version when the same id is installed more than once."""
    args = ['uninstall', *_target(pkg_id, version, None), *_QUIET]
    return run(args, on_line, on_progress)[1]
