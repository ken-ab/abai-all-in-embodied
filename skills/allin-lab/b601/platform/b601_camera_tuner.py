"""「相机参数」page backend: while the page is open it owns both cameras (the live preview and the
recorder yield through the shared locks), exposes every usable UVC control, and saves a full
snapshot into the task's camera-controls.yaml so every recording starts from exactly these values.

Changes that are not saved are rolled back when the page closes, so experiments never leak
into recordings through the camera's own memory."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import threading
import time

import cv2
import yaml

import b601_camera_controls as cc
from b601_task import current_task
from b601_view_feed import publish_frames, recording_requested, try_lock

HERE = Path(__file__).resolve().parent
CONFIG = current_task().camera_controls_file   # tasks/<task>/camera-controls.yaml
ROLES = ("overhead", "wrist")
HEADER = ("# {title} · 两台相机的固定参数（键和单位见 platform/b601_camera_controls.py：数字为手动值，auto 为自动）\n"
          "# 网页「相机参数」页保存时会整块改写对应相机那一段；说明写在这里的文件头，不要写进相机段里。\n")
# On both UGREEN cameras (MJPG 640x480) any zoom above 0 drops the stream to
# about 1 frame/s with black frames in between; pan/tilt only act on a zoomed image.
UNUSABLE = {
    "zoom": "实测开启后画面掉到约 1 帧/秒并夹黑帧，采集需要 25 帧/秒。放大缩小请移动相机或调支架。",
    "pan": "只在变焦后起作用；变焦不可用，所以这一项也固定在默认值。",
    "tilt": "只在变焦后起作用；变焦不可用，所以这一项也固定在默认值。",
}


def saved_controls(role, path=None):
    path = path or CONFIG
    if path is None or not path.is_file():
        return {}
    with path.open(encoding="utf-8") as file:
        return dict((yaml.safe_load(file) or {}).get(role) or {})


def write_controls(role, controls, path=None):
    """Rewrite only the <role>: block of camera-controls.yaml, keeping every other line and comment.
    A task without the file gets a new one."""
    path = path or CONFIG
    if path is None:
        raise RuntimeError("任务配置里没有 cameras.controls，不知道相机参数存到哪。")
    if path.is_file():
        lines = path.read_text(encoding="utf-8").splitlines()
    else:
        lines = HEADER.format(title=current_task().title).splitlines() + [""]

    def indent(line):
        return len(line) - len(line.lstrip(" "))

    start = next((i for i, line in enumerate(lines) if line.strip() == f"{role}:" and indent(line) == 0), None)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    new = [f"{role}:", f"  # 相机参数页 {stamp} 保存"]
    new += [f"  {key}: {value}" for key, value in controls.items()]
    if start is None:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += new
    else:
        end = next((i for i in range(start + 1, len(lines))
                    if lines[i].strip() and indent(lines[i]) == 0), len(lines))
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        lines[start:end] = new
    text = "\n".join(lines) + "\n"
    parsed = (yaml.safe_load(text) or {}).get(role) or {}
    if {k: str(v) for k, v in parsed.items()} != {k: str(v) for k, v in controls.items()}:
        raise RuntimeError(f"写入 {path.name} 后校验不一致，未保存。")
    pending = path.with_suffix(".yaml.tmp")
    pending.write_text(text, encoding="utf-8")
    pending.replace(path)


def frame_metrics(rgb, roi):
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    if roi:
        x0, y0, x1, y1 = roi
        region = gray[int(y0 * h):max(int(y0 * h) + 8, int(y1 * h)), int(x0 * w):max(int(x0 * w) + 8, int(x1 * w))]
    else:
        region = gray
    return {
        "sharpness": round(float(cv2.Laplacian(region, cv2.CV_64F).var()), 1),
        "luma": round(float(region.mean()), 1),
        "clipped": round(float((region >= 250).mean() * 100), 2),
        "dark": round(float((region <= 8).mean() * 100), 2),
    }


class CameraTuner:
    def __init__(self):
        self.interest = 0.0
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.error = ""
        self.session = None
        self.note = None  # (text, level, monotonic time): guidance from a calibration script
        # DirectShow objects stay on one COM thread.
        self.com = ThreadPoolExecutor(1, thread_name_prefix="uvc", initializer=cc.com_init)
        self.worker = threading.Thread(target=self._run, name="camera-tuner", daemon=True)
        self.worker.start()

    def request(self):
        self.interest = time.monotonic()

    def wanted(self):
        return time.monotonic() - self.interest < 4 and not self.stop.is_set()

    def _com(self, fn, *args, **kwargs):
        return self.com.submit(fn, *args, **kwargs).result(timeout=10)

    @staticmethod
    def _snapshot(handle):
        snap = {}
        for info in handle.describe_all():
            if info["key"] in UNUSABLE:
                snap[info["key"]] = info["default"]
            else:
                snap[info["key"]] = "auto" if info["auto"] else info["value"]
        return snap

    def _run(self):
        while not self.stop.wait(0.15):
            if not self.wanted():
                continue
            if recording_requested():
                self.error = "采集程序正在使用相机。录制结束后这里会自动恢复。"
                continue
            # "tuning" makes the idle live preview let go. The recorder outranks this page: it is
            # checked while waiting and while open, so the page never blocks a recording.
            intent = try_lock("tuning")
            if intent is None:
                self.error = "另一个相机参数页正在使用相机。"
                self.stop.wait(1)
                continue
            try:
                with intent:
                    deadline = time.monotonic() + 15
                    while (devices := try_lock("devices")) is None:
                        if recording_requested() or not self.wanted() or time.monotonic() > deadline:
                            break
                        time.sleep(0.04)
                    if devices is None:
                        continue
                    with devices:
                        if not recording_requested():
                            self._session()
            except Exception as exc:
                with self.lock:
                    self.session = None
                    self.error = str(exc)
                self.stop.wait(2)

    def _session(self):
        import rebot_capture as rc

        # publish_frames: the 现场采集 page keeps its live view (and position check) meanwhile.
        # unsure="guess": a dark or bumped camera is what this page is for, so it still opens (by USB ID)
        with rc.open_bound_cameras(unsure="guess") as cameras, publish_frames(cameras, recording=False):
            handles = {role: self._com(cc.CameraControls, cameras[role].device_id) for role in ROLES}
            try:
                for handle in handles.values():  # zoom/pan/tilt back to default if anything moved them
                    fixed = {key: info["default"] for key in UNUSABLE
                             if (info := self._com(handle.describe, key)) and info["value"] != info["default"]}
                    if fixed:
                        self._com(cc.apply_controls, handle, fixed)
                baseline = {role: self._com(self._snapshot, handles[role]) for role in ROLES}
                with self.lock:
                    self.session = {"cameras": cameras, "handles": handles, "baseline": baseline}
                    self.error = ""
                while self.wanted() and not recording_requested():
                    self.stop.wait(0.1)
            finally:
                with self.lock:
                    session, self.session = self.session, None
                for role, handle in handles.items():
                    try:
                        if session is not None:  # roll back anything not saved
                            self._com(cc.apply_controls, handle, session["baseline"][role])
                    finally:
                        self._com(handle.close)

    def _need(self, role):
        if role not in ROLES:
            raise ValueError("没有这台相机")
        if self.session is None:
            raise RuntimeError(self.error or "正在接管相机，请稍候。")
        return self.session

    def set_note(self, text, level="info"):
        """Show a guidance line on the page (a calibration script refreshes it; it fades after 15 s)."""
        text = str(text or "").strip()[:300]
        self.note = (text, level if level in ("info", "act", "done", "error") else "info", time.monotonic()) if text else None
        return {"note": text}

    def _note(self):
        note = self.note
        if note and time.monotonic() - note[2] < 15:
            return {"text": note[0], "level": note[1]}
        return None

    def state(self, role, roi=None):
        self.request()
        note = self._note()
        with self.lock:
            session = self.session
            if role not in ROLES:
                raise ValueError("没有这台相机")
            if session is None:
                return {"ready": False, "role": role, "error": self.error, "saved": saved_controls(role), "note": note}
            infos = self._com(session["handles"][role].describe_all)
            camera = session["cameras"][role]
            with camera.frame_lock:
                rgb = camera.latest_frame
            baseline = dict(session["baseline"][role])
        for info in infos:
            info["unusable"] = UNUSABLE.get(info["key"])
        return {
            "ready": True, "role": role, "controls": infos, "saved": saved_controls(role), "baseline": baseline,
            "metrics": frame_metrics(rgb, roi) if rgb is not None else None, "note": note,
        }

    def set(self, role, key, value=None, auto=False):
        with self.lock:
            handle = self._need(role)["handles"][role]
            if key in UNUSABLE:
                raise ValueError(UNUSABLE[key])
            if key not in cc.CONTROLS:
                raise ValueError("没有这个参数")
            info = self._com(handle.describe, key)
            if info is None:
                raise ValueError("这台相机不支持这个参数")
            if auto:
                if not info["can_auto"]:
                    raise ValueError(f"{info['label']}没有自动模式")
                self._com(handle.set, key, None, auto=True)
            else:
                number = int(round(float(value)))
                if not info["min"] <= number <= info["max"]:
                    raise ValueError(f"{info['label']}的范围是 {info['min']} 到 {info['max']}")
                self._com(handle.set, key, number)
            return self._com(handle.describe, key)

    def save(self, role):
        with self.lock:
            session = self._need(role)
            snap = self._com(self._snapshot, session["handles"][role])
            write_controls(role, snap)
            session["baseline"][role] = snap
            return snap

    def revert(self, role):
        with self.lock:
            session = self._need(role)
            self._com(cc.apply_controls, session["handles"][role], session["baseline"][role])
            return session["baseline"][role]

    def stream(self, handler, role):
        if role not in ROLES:
            raise FileNotFoundError(role)
        handler.send_response(200)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        handler.end_headers()
        if handler.command == "HEAD":
            return
        handler.connection.settimeout(2)
        last = None
        while self.wanted():
            session = self.session
            if session is None:
                time.sleep(0.2)
                continue
            camera = session["cameras"][role]
            with camera.frame_lock:
                rgb, stamp = camera.latest_frame, camera.latest_timestamp
            if rgb is not None and stamp != last:
                ok, jpeg = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 85])
                if ok:
                    data = jpeg.tobytes()
                    handler.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                        + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
                    handler.wfile.flush()
                last = stamp
            time.sleep(0.03)

    def close(self):
        self.stop.set()
        self.worker.join(timeout=15)
        self.com.shutdown(wait=False)
