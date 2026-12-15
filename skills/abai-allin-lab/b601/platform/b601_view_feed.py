"""Local video fan-out. Only one process owns the USB devices at a time."""

from contextlib import contextmanager
import mmap
import msvcrt
from pathlib import Path
import struct
import tempfile
import threading
import time

import cv2


ROLES = ("overhead", "wrist")
CAPACITY = 512 * 1024
SLOT = struct.Struct("<QdIB3x")
MAP_NAME = r"Local\B601_LivePreview_RGB_V1"
LOCK_DIR = Path(tempfile.gettempdir()) / "b601-view-feed"


def try_lock(name):
    LOCK_DIR.mkdir(exist_ok=True)
    handle = (LOCK_DIR / (name + ".lock")).open("a+b")
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle  # Closing the handle releases the Windows byte-range lock.


def recording_requested():
    claim = try_lock("recording")
    if claim is None:
        return True
    claim.close()
    return False


def tuning_requested():
    """The 相机参数 page wants the cameras; the idle preview yields to it (the recorder outranks both)."""
    claim = try_lock("tuning")
    if claim is None:
        return True
    claim.close()
    return False


def brightness_calibrating():
    """The recorder is stepping exposure/gain (b601_camera_brightness.ensure holds this lock)."""
    claim = try_lock("brightness")
    if claim is None:
        return True
    claim.close()
    return False


@contextmanager
def recording_devices():
    intent = try_lock("recording")
    if intent is None:
        raise RuntimeError("另一个采集进程正在使用相机")
    with intent:
        deadline = time.monotonic() + 15
        while (devices := try_lock("devices")) is None:
            if time.monotonic() >= deadline:
                raise RuntimeError("等待双相机从预览切换到采集超时")
            time.sleep(.04)
        with devices:
            yield


class FrameMap:
    def __init__(self):
        self.mem = mmap.mmap(-1, 16 + 2 * (CAPACITY + SLOT.size), tagname=MAP_NAME)

    def touch(self):
        struct.pack_into("<d", self.mem, 0, time.perf_counter())

    def watched(self):
        return 0 <= time.perf_counter()-struct.unpack_from("<d", self.mem, 0)[0] < 4

    @staticmethod
    def offset(role):
        return 16 + ROLES.index(role) * (CAPACITY + SLOT.size)

    def put(self, role, stamp, jpeg, recording):
        if not 0 < len(jpeg) <= CAPACITY:
            return
        offset = self.offset(role)
        version = time.perf_counter_ns() * 2
        SLOT.pack_into(self.mem, offset, version-1, stamp, len(jpeg), int(recording))
        start = offset+SLOT.size
        self.mem[start:start+len(jpeg)] = jpeg
        struct.pack_into("<Q", self.mem, offset, version)

    def get(self, role):
        offset = self.offset(role)
        version,stamp,length,recording = SLOT.unpack_from(self.mem, offset)
        if not version or version%2 or not 0 < length <= CAPACITY or not 0 <= time.perf_counter()-stamp < 1.1:
            return None
        start = offset+SLOT.size
        data = self.mem[start:start+length]
        if struct.unpack_from("<Q", self.mem, offset)[0] != version:
            return None
        return version, stamp, bool(recording), data


@contextmanager
def publish_frames(cameras, *, recording):
    stop = threading.Event()
    def work():
        shared = FrameMap()
        previous = {}
        try:
            while not stop.is_set():
                if shared.watched():
                    for role,camera in cameras.items():
                        with camera.frame_lock:
                            rgb, stamp = camera.latest_frame, camera.latest_timestamp
                        if rgb is None or stamp is None or stamp == previous.get(role) or time.perf_counter()-stamp > .55:
                            continue
                        image = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
                        ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 80])
                        if ok:
                            shared.put(role, stamp, data.tobytes(), recording)
                            previous[role] = stamp
                stop.wait(.10)
        finally:
            shared.mem.close()
    worker = threading.Thread(target=work, name="camera-preview-encoder", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join()


class LiveFeed:
    def __init__(self):
        self.frames = FrameMap()
        self.interest = 0.
        self.error = ""
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self._idle_preview, name="idle-camera-preview", daemon=True)
        self.worker.start()

    def request(self):
        self.interest = time.monotonic()
        self.frames.touch()

    def wanted(self):
        return time.monotonic()-self.interest < 3 and not self.stop.is_set()

    def _idle_preview(self):
        from rebot_capture import open_bound_cameras
        while not self.stop.wait(.12):
            if not self.wanted() or recording_requested() or tuning_requested():
                continue
            devices = try_lock("devices")
            if devices is None:
                continue
            failed = False
            with devices:
                if recording_requested() or tuning_requested():
                    continue
                try:
                    # unsure="guess": when the pictures do not tell the cameras apart, still show them (by USB ID)
                    with open_bound_cameras(unsure="guess") as cams, publish_frames(cams, recording=False):
                        self.error = ""
                        while self.wanted() and not recording_requested() and not tuning_requested():
                            self.stop.wait(.04)
                except Exception as error:
                    self.error = str(error)
                    failed = True
            if failed:
                self.stop.wait(1)

    def close(self):
        self.stop.set()
        self.worker.join()
        self.frames.mem.close()
