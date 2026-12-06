"""A recorder started from the 现场采集 page ends itself, the safe way, when that page's program is gone.

The page (episode_viewer.py → b601_web_console.Console.start) starts a recorder in its own console window and
passes B601_WEB_PARENT=<pid>:<start time ms>. If the page's program ends (its window closed), nobody drives the
recorder any more, yet it keeps the CAN adapter (PCAN) and the cameras: the next recorder then
fails with PCAN_ERROR_INITIALIZE. This thread notices within about a second and presses, in the recorder's own
console, the keys a person would press, read off the same console markers the page uses:

    during a take (拖动 / 采集 / 推理 / 接管) ... Q          stop: back to the start pose under power, save
    rollout result (本条结果) ................... X + Enter  the interrupted take is marked invalid
    ready or task prompt ........................ Q + Enter  the recorder ends (at the start pose)
    returning, busy, starting ................... wait
    return paused (回位暂停) .................... wait: the arm stays powered where it stopped until a person
                                                 presses Enter (retry) or Esc. Never Esc from here: releasing
                                                 the arm can drop it.

So the arm is only released where the recorder itself releases it: at the start pose, or on Esc / overheat.
A recorder started by hand (no B601_WEB_PARENT) is left alone.
"""

import ctypes as ct
from ctypes import wintypes as w
import os
import threading
import time

CHECK_S = 1.0       # how often the page's program is looked for
ACT_S = 2.0         # pause after each key, so the recorder has answered before the screen is read again
_started = False


def parent_spec(value=None):
    """(pid, start time in ms) from B601_WEB_PARENT, or None."""
    value = os.environ.get("B601_WEB_PARENT") if value is None else value
    try:
        pid, created = str(value).split(":")
        return int(pid), int(created)
    except ValueError:
        return None


def spec_for(pid):
    """B601_WEB_PARENT for a process (the page passes its own)."""
    import psutil
    return f"{pid}:{int(psutil.Process(pid).create_time() * 1000)}"


def alive(pid, created_ms):
    import psutil
    try:
        return abs(int(psutil.Process(pid).create_time() * 1000) - created_ms) < 2000   # not a reused pid
    except psutil.Error:
        return False


def next_key(state, keys):
    """(key, whole line?) to press for a recorder state (b601_web_console.collector_state), or None to wait."""
    if state == "prompt":
        if "x" in keys:                 # rollout result: the take was cut short
            return "x", True
        if "q" in keys:
            return "q", True
    elif state == "episode" and "q" in keys:   # 回位暂停 offers only Enter / Esc: wait there
        return "q", False
    return None


# ---------------------------------------------------------------- this process's own console

def _kernel():
    k = ct.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = w.HANDLE
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    return k


def _open(k, name, access):
    handle = k.CreateFileW(name, access, 3, None, 3, 0, None)
    if handle == ct.c_void_p(-1).value:
        raise ct.WinError(ct.get_last_error())
    return w.HANDLE(handle)


def console_rows(lines=115):
    """The last rows of this process's console window, as the page reads them."""
    from b601_web_console import BufferInfo, Coord
    k = _kernel()
    out = _open(k, "CONOUT$", 0xC0000000)
    try:
        info = BufferInfo()
        if not k.GetConsoleScreenBufferInfo(out, ct.byref(info)):
            raise ct.WinError(ct.get_last_error())
        rows = []
        for y in range(max(0, info.cursor.Y - lines), info.cursor.Y + 1):
            buffer = ct.create_unicode_buffer(info.size.X + 1)
            count = w.DWORD()
            if not k.ReadConsoleOutputCharacterW(out, buffer, info.size.X, Coord(0, y), ct.byref(count)):
                raise ct.WinError(ct.get_last_error())
            rows.append(buffer.value.rstrip())
        return rows
    finally:
        k.CloseHandle(out)


def press(key, line):
    """Type `key` (plus Enter for a line prompt) into this process's console, as the page does."""
    from b601_web_console import InputRecord, KeyEvent
    k = _kernel()
    to_vk = ct.WinDLL("user32", use_last_error=True).MapVirtualKeyW
    data = {"enter": "\r", "esc": "\x1b", "space": " "}.get(key, key) + ("\r" if line and key != "enter" else "")
    records = [InputRecord(1, KeyEvent(down, 1, ord(char.upper()), to_vk(ord(char.upper()), 0), char, 0))
               for char in data for down in (True, False)]
    block = (InputRecord * len(records))(*records)
    written = w.DWORD()
    inp = _open(k, "CONIN$", 0xC0000000)
    try:
        if not k.WriteConsoleInputW(inp, block, len(block), ct.byref(written)):
            raise ct.WinError(ct.get_last_error())
    finally:
        k.CloseHandle(inp)


# ---------------------------------------------------------------- the watch

def _wind_down(program):
    from b601_web_console import collector_state
    print("\n采集网页已经关掉：这个窗口自动收尾。正在录的一条带力回起始位、保存；之后程序结束。"
          "回位暂停时会一直上力停住，等人来按 Enter 或 Esc。", flush=True)
    while True:
        try:
            state, _, keys = collector_state(program, console_rows())
            action = next_key(state, keys)
            if action is not None:
                press(*action)
        except OSError:
            pass    # the console is busy for a moment; read it again
        time.sleep(ACT_S)


def _watch(pid, created_ms, program):
    while alive(pid, created_ms):
        time.sleep(CHECK_S)
    _wind_down(program)


def watch_web_parent(program):
    """Start the watch when this recorder was started by the page (B601_WEB_PARENT set); program is the page's
    name for it: teach, follow or rollout. Safe to call more than once."""
    global _started
    spec = parent_spec()
    if spec is None or _started or os.name != "nt":
        return False
    _started = True
    threading.Thread(target=_watch, args=(*spec, program), name="web-parent-watch", daemon=True).start()
    return True
