"""Key presses for the recorders' control loops, read off the loop by a background thread.

A 25 Hz loop that polls msvcrt.kbhit() itself gets late frames, some by more than 100 ms: at times the
console host answers slowly, and kbhit holds the GIL while it waits. Two identical test loops side by
side: with kbhit 2-3 % of frames over 45 ms, without it almost none.

Here a daemon thread calls the C runtime's own _kbhit/_getwch (the functions msvcrt wraps, same
ucrtbase instance) through ctypes, which releases the GIL, so a slow console only delays this thread.
It stands aside while the main thread is in input(), so it never takes characters meant for a prompt,
and drops whatever was pressed before that prompt.
"""

from collections import deque
from contextlib import contextmanager
import ctypes
import threading
import time

POLL_S = 0.005


class ConsoleKeys:
    def __init__(self):
        self._crt = ctypes.CDLL("ucrtbase")
        self._crt._kbhit.restype = ctypes.c_int
        self._crt._getwch.restype = ctypes.c_ushort
        self._keys = deque()
        self._lock = threading.Lock()      # guards _keys
        self._console = threading.Lock()   # held by the thread during CRT calls, by the main thread in input()
        self._active = False
        self._thread = None

    def _loop(self):
        while True:
            time.sleep(POLL_S)
            if not self._active:
                continue
            with self._console:
                if not self._active:
                    continue
                while self._crt._kbhit():
                    key = chr(self._crt._getwch())
                    if key in ("\x00", "\xe0"):     # arrow / function keys: drop the second half too
                        self._crt._getwch()
                        continue
                    with self._lock:
                        self._keys.append(key)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="console-keys", daemon=True)
            self._thread.start()
        self._active = True

    def take(self):
        """Keys pressed since the last call, oldest first (characters as msvcrt.getwch returns them)."""
        self.start()
        with self._lock:
            keys = list(self._keys)
            self._keys.clear()
        return keys

    @contextmanager
    def paused(self):
        """Around input(): the thread leaves the console alone and earlier key presses are dropped."""
        was = self._active
        self._active = False
        with self._console:
            with self._lock:
                self._keys.clear()
            try:
                yield
            finally:
                self._active = was


KEYS = ConsoleKeys()
