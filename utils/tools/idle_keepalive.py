"""Idle keepalive: stop Windows counting the PC as idle (Teams stays Available, no screen saver / lock).

Every `interval_s` seconds, if there has been no input for that long, it sends one zero-distance
mouse move with SendInput. Windows counts that as user input (it resets the idle timer that Teams,
the screen saver and the idle lock read), but the cursor doesn't move and nothing is typed.

Why not pynput: pynput's ``mouse.Controller().move()`` uses SetCursorPos, which does NOT reset the
idle timer; its key presses do, but they reach the focused app. ctypes only, no extra packages.
Windows only. Policies that lock the PC on a fixed schedule (not on idle) are not affected.

Run directly (asks for the interval, Ctrl+C stops):
    python lib-utils/utils/tools/idle_keepalive.py

API:
    from utils.tools.idle_keepalive import keep_alive, idle_seconds, nudge
    keep_alive(60)                 # blocks; pass stop=threading.Event() to end it from another thread
    idle_seconds()                 # seconds since the last keyboard/mouse input
"""
import ctypes
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable

if sys.platform != 'win32':
    raise ImportError('idle_keepalive is Windows only')

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_kernel32 = ctypes.WinDLL('kernel32')

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
DEFAULT_INTERVAL_S = 60


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.UINT), ('dwTime', wintypes.DWORD)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG), ('mouseData', wintypes.DWORD),
                ('dwFlags', wintypes.DWORD), ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class _KEYBDINPUT(ctypes.Structure):  # only here so the union has the full INPUT size (40 bytes on x64)
    _fields_ = [('wVk', wintypes.WORD), ('wScan', wintypes.WORD), ('dwFlags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [('mi', _MOUSEINPUT), ('ki', _KEYBDINPUT)]

    _anonymous_ = ('u',)
    _fields_ = [('type', wintypes.DWORD), ('u', _U)]


_user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
_user32.SendInput.restype = wintypes.UINT
_user32.GetLastInputInfo.argtypes = (ctypes.POINTER(_LASTINPUTINFO),)
_kernel32.GetTickCount.restype = wintypes.DWORD


def idle_seconds() -> float:
    """Seconds since the last keyboard or mouse input on this PC (what Teams' Away timer reads)."""
    info = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO))
    if not _user32.GetLastInputInfo(ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return ((_kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000  # tick count wraps every 49.7 days


def nudge() -> bool:
    """Send one zero-distance mouse move: resets the idle timer, the cursor stays put. True if sent."""
    inp = _INPUT(type=INPUT_MOUSE, mi=_MOUSEINPUT(0, 0, 0, MOUSEEVENTF_MOVE, 0, 0))
    return _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1


def keep_alive(interval_s: float = DEFAULT_INTERVAL_S, stop: threading.Event | None = None,
               on_nudge: Callable[[float], None] | None = None) -> None:
    """Keep the PC from going idle until `stop` is set (blocks).

    Checks every `interval_s` seconds and nudges only if there was no input for at least that long,
    so nothing is sent while you're using the PC. `on_nudge(idle_s)` is called after each nudge.
    """
    if interval_s < 1:
        raise ValueError(f'interval_s must be at least 1, got {interval_s}')
    stop = stop or threading.Event()
    while not stop.wait(interval_s):
        idle = idle_seconds()
        if idle >= interval_s - 0.5 and nudge() and on_nudge:  # 0.5 s slack for timer granularity
            on_nudge(idle)


def _ask_interval() -> float:
    while True:
        text = input(f'Fake input every how many seconds of idle? [{DEFAULT_INTERVAL_S}]: ').strip()
        if not text:
            return DEFAULT_INTERVAL_S
        try:
            value = float(text)
        except ValueError:
            value = 0
        if value >= 1:
            return value
        print('  Enter a number of seconds, 1 or more (Teams goes Away after about 300).')


def main() -> int:
    print('Idle keepalive: keeps Windows (and Teams) from going idle.')
    try:
        interval = _ask_interval()
    except (KeyboardInterrupt, EOFError):
        print()
        return 0
    print(f'Running: a zero-distance mouse move after every {interval:g} s without input. Ctrl+C stops.')
    try:
        keep_alive(interval, on_nudge=lambda idle: print(
            f'{time.strftime("%H:%M:%S")}  idle {idle:.0f} s -> nudged'))
    except KeyboardInterrupt:
        print('Stopped.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
