"""Local LeRobot recording and per-frame camera timestamps for rebot-follow.cmd."""

import csv
import json
import os
import subprocess
from collections import deque
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Condition, Event, Thread
from time import perf_counter

import numpy as np


from b601_task import current_rig, current_task

RIG = current_rig()
RUNTIME = RIG.runtime_dir()
FFMPEG = RUNTIME / "ffmpeg/ffmpeg.exe"
# These identical UGREEN cameras have port-dependent Windows instance IDs. The known USB port layouts
# (identified from paired wrist and overhead images) are listed in the rig file, cameras.layouts.
CAMERA_LAYOUTS = RIG.camera_layouts()
CAMERA_ROLES = ("wrist", "overhead")
CAMERA_LABELS = {"wrist": "腕部", "overhead": "俯视"}
CAMERA_PREFLIGHT_EXIT = 3
VIDEO_INTERFACE = "{65e8773d-8f56-11d0-a3b9-00a0c9223196}"
RECORD_QUEUE_FRAMES = 8
TELEMETRY_FLUSH_S = 1.0


class CameraFrameError(RuntimeError):
    """The required camera has no usable frame."""


class FollowerReadError(RuntimeError):
    """A follower angle request failed, with the addressed device attached."""

    def __init__(self, message, request):
        super().__init__(message)
        self.request = request


def directshow_camera_indices():
    return {name: index for name, (index, _) in directshow_cameras().items()}


def directshow_cameras():
    """Role -> (OpenCV DirectShow index, USB instance ID) for the bound cameras that are present."""
    if not FFMPEG.is_file():
        raise CameraFrameError(f"找不到用于识别相机的 FFmpeg：{FFMPEG}")
    try:
        sources = subprocess.run(
            [str(FFMPEG), "-hide_banner", "-sources", "dshow"],
            capture_output=True, check=True, timeout=8, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise CameraFrameError(f"无法读取 DirectShow 相机列表：{exc}") from exc

    # FFmpeg lists the DirectShow video category first, in enumeration order.
    # Keep non-USB entries here because they can also occupy an OpenCV index.
    monikers = [line.strip().partition(" [")[0].casefold()
                for line in sources.splitlines() if line.lstrip().startswith("@device_")]
    def video_moniker(device_id):
        pnp_id = device_id.replace("\\", "#")
        return rf"@device_pnp_\\?\{pnp_id}#{VIDEO_INTERFACE}\global".casefold()

    roles = select_layout(lambda device_id: video_moniker(device_id) in monikers)
    found = {}
    for name, device_ids in roles.items():
        expected = {video_moniker(device_id): device_id for device_id in device_ids}
        matches = [(index, expected[moniker]) for index, moniker in enumerate(monikers) if moniker in expected]
        if len(matches) > 1:
            raise CameraFrameError(f"同时检测到多个匹配{CAMERA_LABELS[name]}视角的 USB 设备，无法确定相机。")
        if matches:
            found[name] = matches[0]
    return found


def select_layout(present, layouts=None):
    """Role -> USB instance IDs of the first rig layout whose when_present device is plugged in
    (present(device_id) -> bool); the last layout, which has no when_present, is the fallback.
    E.g. a second layout in which the overhead camera uses the port the wrist camera had in the first."""
    for _name, when_present, roles in layouts or CAMERA_LAYOUTS:
        if when_present is None or present(when_present):
            return roles
    raise CameraFrameError("本机配置里的相机接法都不匹配。")


def require_camera_indices():
    return {name: index for name, (index, _) in require_cameras().items()}


def require_cameras():
    found = directshow_cameras()
    missing = [CAMERA_LABELS[name] for name in CAMERA_ROLES if name not in found]
    if missing:
        raise CameraFrameError(f"未识别到已绑定的{'、'.join(missing)}相机，请检查 USB 连接。")
    return found


def duplicate_camera_views(cameras, configs):
    """Some DShow drivers open the same fallback camera for two valid indices when one is busy."""
    import cv2
    from time import sleep

    previous_stamps = None
    for sample in range(2):
        thumbnails, stamps = [], []
        for role in ("overhead", "wrist"):
            camera = cameras[role]
            with camera.frame_lock:
                frame, stamp = camera.latest_frame, camera.latest_timestamp
            if frame is None or stamp is None:
                return False
            gray = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY), (96,72), interpolation=cv2.INTER_AREA)
            if configs[role].get("rotation") == 180:
                gray = cv2.rotate(gray, cv2.ROTATE_180)
            thumbnails.append(gray)
            stamps.append(stamp)
        if min(float(gray.std()) for gray in thumbnails) < 14:
            return False
        a,b = thumbnails
        if float(cv2.matchTemplate(a,b,cv2.TM_CCOEFF_NORMED)[0,0]) < .985 or cv2.norm(a,b,cv2.NORM_L1)/a.size > 10:
            return False
        if previous_stamps and any(later==earlier for earlier,later in zip(previous_stamps,stamps)):
            return False
        previous_stamps = stamps
        if sample == 0:
            sleep(.12)
    return True


@contextmanager
def connect_cameras(*, optional_overhead=False):
    from b601_view_feed import recording_devices, publish_frames
    with recording_devices(), open_bound_cameras(optional_overhead=optional_overhead) as cameras:
        with publish_frames(cameras, recording=True):
            yield cameras


def lock_camera_controls(camera, name, device_id, controls):
    """Apply the fixed UVC controls from the task's camera-controls.yaml once the camera is streaming.

    Keys and units are those of b601_camera_controls (DirectShow): a number sets a manual value,
    "auto" switches that control to automatic. Measured on the UGREEN 2K cameras: values set
    before streaming can be lost and the first value after leaving auto can be ignored, so set
    everything, wait, set again, wait, then verify the read-back."""
    if not controls:
        return
    from time import sleep
    from b601_camera_controls import CONTROLS, CameraControls, apply_controls

    unknown = set(controls) - set(CONTROLS)
    if unknown:
        raise CameraFrameError(f"{CAMERA_LABELS[name]}相机配置里有未知的 controls：{sorted(unknown)}")
    with CameraControls(device_id) as handle:
        for _ in range(2):
            try:
                readback = apply_controls(handle, controls)
            except OSError as exc:
                raise CameraFrameError(f"{CAMERA_LABELS[name]}相机不接受 controls：{exc}") from exc
            sleep(0.4)
    applied = {}
    for key, target in controls.items():
        info = readback[key]
        if info is None:
            raise CameraFrameError(f"{CAMERA_LABELS[name]}相机不支持 {key}")
        want_auto = isinstance(target, str) and target.strip().lower() == "auto"
        if info["auto"] != want_auto or (not want_auto and info["value"] != round(float(target))):
            raise CameraFrameError(f"{CAMERA_LABELS[name]}相机 {key} 设为 {target}，回读 "
                                   f"{'自动' if info['auto'] else info['value']}")
        applied[key] = "auto" if want_auto else info["value"]
    camera.locked_controls = applied
    print(f"{CAMERA_LABELS[name]}相机已锁定：" + "，".join(f"{k}={v}" for k, v in applied.items()), flush=True)


def camera_controls(name, controls):
    """The task's camera-controls.yaml with the last brightness calibration (exposure, gain) on top.

    Gain is pinned to 0 unless the yaml or the calibration says otherwise, so an old manual gain
    cannot linger in the camera (see b601_camera_brightness.py)."""
    if not controls:
        return controls
    from b601_camera_brightness import calibrated_controls
    return {"gain": 0, **controls, **calibrated_controls(name)}


def camera_configs(rig=None, task=None):
    """Role -> camera settings: the rig's stream format and
    rotation (same for every task) plus the task's fixed controls (they depend on the scene)."""
    rig, task = rig or RIG, task or current_task()
    controls = task.camera_controls()
    configs = {}
    for role in CAMERA_ROLES:
        config = dict(rig.cameras.common)
        config["rotation"] = rig.cameras.rotation[role]
        if controls.get(role):
            config["controls"] = controls[role]
        configs[role] = config
    return configs


@contextmanager
def open_bound_cameras(*, optional_overhead=False):
    from lerobot.cameras.configs import Cv2Backends
    from lerobot.cameras.opencv.camera_opencv import OpenCVCamera
    from lerobot.cameras.opencv.configuration_opencv import OpenCVCameraConfig

    configs = camera_configs()

    found = directshow_cameras() if optional_overhead else require_cameras()
    indices = {name: index for name, (index, _) in found.items()}
    cameras = {}
    opened = []
    with ExitStack() as stack:
        for name in ("wrist", "overhead"):
            config = {key: value for key, value in configs[name].items() if key not in ("type", "controls")}
            if config.get("backend") != Cv2Backends.DSHOW:
                raise CameraFrameError("本机的相机 USB 绑定需要 DirectShow 后端。")
            index = indices.get(name)
            # Keep the configured image dimensions for black-frame fallback.
            config["index_or_path"] = -1 if index is None else index
            camera = OpenCVCamera(OpenCVCameraConfig(**config))
            try:
                if index is None:
                    raise CameraFrameError(f"未找到已绑定的 {name} 相机，请检查原 USB 接口。")
                camera.connect()
            except Exception as exc:
                if name != "overhead" or not optional_overhead:
                    raise CameraFrameError(f"无法打开{CAMERA_LABELS[name]}相机：{exc}") from exc
                print(f"俯视相机暂时无法打开，采集时用黑帧占位。{exc}", flush=True)
            else:
                stack.callback(camera.disconnect)
                opened.append(name)
                camera.device_id = found[name][1]
                lock_camera_controls(camera, name, found[name][1], camera_controls(name, configs[name].get("controls")))
            cameras[name] = camera
        current_indices = directshow_camera_indices()
        if any(current_indices.get(name) != indices[name] for name in opened):
            raise CameraFrameError("相机列表在打开期间发生变化，请待 USB 连接稳定后重试。")
        if len(opened)==2 and duplicate_camera_views(cameras, configs):
            raise CameraFrameError("两路实际返回同一个机位。请关闭 Windows「相机」或其他 USB 预览，再重新读取。")
        print("相机已按 USB 设备 ID 打开。" + "、".join(
            f"{CAMERA_LABELS[name]} {indices[name]} 号" for name in opened
        ) + "。", flush=True)
        yield cameras


def camera_frames(cameras, *, overhead_placeholder=None, allow_missing=()):
    images, timestamps = {}, {}
    for name, camera in cameras.items():
        # The SDK's capture thread publishes the image and host timestamp together.
        with camera.frame_lock:
            image, timestamp = camera.latest_frame, camera.latest_timestamp
        if image is None or timestamp is None or perf_counter() - timestamp > 0.5:
            if name in allow_missing:
                image = np.zeros((camera.height, camera.width, 3), dtype=np.uint8)
            elif name == "overhead" and overhead_placeholder is not None:
                image = overhead_placeholder
            else:
                raise CameraFrameError(f"{name} 相机没有新画面，请检查相机连接。")
            timestamp = None
        images[name], timestamps[name] = image, timestamp
    return images, timestamps


def open_dataset(root, follower, cameras, fps, *, extra_features=None):
    from lerobot.configs.video import RGBEncoderConfig
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    from lerobot.utils.feature_utils import hw_to_dataset_features

    options = dict(
        repo_id=f"local/{root.name}", root=root, video_backend="pyav",
        streaming_encoding=True, encoder_threads=2,
        rgb_encoder=RGBEncoderConfig(vcodec="h264", preset="ultrafast", crf=23, g=12),
    )
    if root.is_dir():
        return LeRobotDataset.resume(**options)

    camera_features = {name: (camera.height, camera.width, 3) for name, camera in cameras.items()}
    features = hw_to_dataset_features(follower.action_features, "action")
    features.update(hw_to_dataset_features(follower.observation_features | camera_features, "observation"))
    if extra_features:
        features.update(extra_features)
    return LeRobotDataset.create(
        fps=fps, features=features, robot_type=follower.name, use_videos=True, **options,
    )


def append_frame(dataset, task, observation, action, *, extra_values=None):
    from lerobot.utils.feature_utils import build_dataset_frame

    dataset.add_frame({
        **build_dataset_frame(dataset.features, observation, prefix="observation"),
        **build_dataset_frame(dataset.features, action, prefix="action"),
        **(extra_values or {}),
        "task": task,
    })
    # This LeRobot encoder can drop frames when saturated. Refuse that episode rather
    # than saving image streams whose frame indices no longer match the joint data.
    encoder = dataset.writer._streaming_encoder
    if any(encoder._dropped_frames.values()):
        raise RuntimeError("视频编码没有跟上，当前条未保存为有效 episode。")


class EpisodeWriter:
    """Write paired dataset frames and telemetry outside the control loop."""

    def __init__(self, dataset, task, telemetry, header, *, flush=None):
        self._pending = deque()
        self._ready = Condition()
        self._closing = False
        self._failure = None
        self._finished = Event()
        self._thread = Thread(
            target=self._write_frames, args=(dataset, task, telemetry, header, flush),
            name="episode-writer",
        )

    def __enter__(self):
        self._thread.start()
        return self

    def check(self):
        if self._failure is not None:
            raise RuntimeError(f"录像写入失败（{self._failure}）") from self._failure
        if len(self._pending) >= RECORD_QUEUE_FRAMES:
            raise RuntimeError("录像写入积压，本条录制已中止。")

    def submit(self, observation, action, row):
        with self._ready:
            self.check()
            self._pending.append((observation, action, row))
            self._ready.notify()

    def __exit__(self, exc_type, exc, traceback):
        with self._ready:
            self._closing = True
            if exc_type is not None and not issubclass(exc_type, (CameraFrameError, FollowerReadError)):
                self._pending.clear()
            self._ready.notify()

        # Keep the dataset and CSV open until the writer has stopped, even on Ctrl+C.
        interrupted = None
        while not self._finished.is_set():
            try:
                self._finished.wait(0.05)
            except KeyboardInterrupt as exc:
                interrupted = exc
        self._thread.join()
        if interrupted is not None:
            raise interrupted
        if exc is None:
            self.check()
        elif self._failure is not None:
            exc.add_note(f"后台写入也报告错误：{self._failure}")

    def _write_frames(self, dataset, task, telemetry, header, flush):
        try:
            telemetry.writerow(header)
            next_flush = perf_counter() + TELEMETRY_FLUSH_S
            while True:
                with self._ready:
                    self._ready.wait_for(lambda: self._pending or self._closing)
                    if not self._pending:
                        return
                    observation, action, row = self._pending.popleft()
                append_frame(dataset, task, observation, action)
                telemetry.writerow(row)
                if flush is not None and perf_counter() >= next_flush:
                    flush()
                    next_flush = perf_counter() + TELEMETRY_FLUSH_S
        except BaseException as exc:
            self._failure = exc
        finally:
            self._finished.set()


def write_fault_log(directory, report):
    directory.mkdir(exist_ok=True)
    temporary = directory / "fault.json.tmp"
    temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(directory / "fault.json")


def preserve_interrupted_episode(dataset, partial_trace, report, *, keep_video=True):
    directory = partial_trace.with_name(partial_trace.name.removesuffix(".partial.csv") + "-interrupted")
    report["artifacts"] = {}
    if not keep_video:
        report["artifacts"]["partial_telemetry"] = f"../{partial_trace.name}"
        report["video_archive_error"] = "未确认从臂失能，跳过视频收尾。"
        write_fault_log(directory, report)
        return directory

    # Commit the error record before waiting on the video encoder.
    write_fault_log(directory, report)
    try:
        if partial_trace.is_file():
            telemetry = directory / "telemetry.csv"
            partial_trace.replace(telemetry)
            report["artifacts"]["telemetry"] = telemetry.name
            count, last = 0, None
            with telemetry.open(encoding="utf-8", newline="") as file:
                for count, last in enumerate(csv.DictReader(file), 1):
                    pass
            report["telemetry_rows"] = count
            report["last_telemetry_row"] = last
    except (OSError, csv.Error, UnicodeError) as exc:
        report["telemetry_archive_error"] = str(exc)
    write_fault_log(directory, report)

    try:
        buffer = dataset.writer.episode_buffer
        if buffer is not None and buffer["size"]:
            encoder = dataset.writer._streaming_encoder
            report["encoder_dropped_frames"] = dict(encoder._dropped_frames)
            streams = encoder.finish_episode()
            for name in ("wrist", "overhead"):
                path, _ = streams[f"observation.images.{name}"]
                if path.is_file() and path.stat().st_size > 0:
                    video = directory / f"{name}.mp4"
                    path.replace(video)
                    report["artifacts"][name] = video.name
    except Exception as exc:
        report["video_archive_error"] = str(exc)
    write_fault_log(directory, report)
    return directory
