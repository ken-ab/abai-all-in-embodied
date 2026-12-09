"""Local LeRobot recording and per-frame camera timestamps for rebot-follow.cmd."""

import csv
import json
import os
import re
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
# The rig file's cameras.layouts list the cameras' Windows USB instance IDs. Two identical cameras report the same
# serial number, so those IDs follow the USB port and the order Windows finds them in, and can swap after a
# replug or a reboot. For a task with an overhead reference the IDs are only a first guess and the model filter;
# open_bound_cameras then tells the two apart on the pictures. Without a reference the IDs decide.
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


def dshow_monikers():
    """FFmpeg's DirectShow device list as lower-case monikers, in OpenCV's DirectShow index order."""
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
    return [line.strip().partition(" [")[0].casefold()
            for line in sources.splitlines() if line.lstrip().startswith("@device_")]


def video_moniker(device_id):
    pnp_id = device_id.replace("\\", "#")
    return rf"@device_pnp_\\?\{pnp_id}#{VIDEO_INTERFACE}\global".casefold()


def moniker_device_id(moniker):
    """USB instance ID of a USB video moniker (video_moniker reversed), else None."""
    head, tail = rf"@device_pnp_\\?\usb#", rf"#{VIDEO_INTERFACE}\global".casefold()
    if not (moniker.startswith(head) and moniker.endswith(tail)):
        return None
    return ("usb#" + moniker[len(head):-len(tail)]).replace("#", "\\").upper()


def camera_model(device_id):
    """'vid_xxxx&pid_xxxx' of a USB instance ID or moniker: identical cameras share it."""
    match = re.search(r"vid_[0-9a-f]{4}&pid_[0-9a-f]{4}", device_id, re.IGNORECASE)
    return match.group(0).casefold() if match else None


def same_model_cameras(monikers, layouts=None):
    """[(index, USB instance ID)] of the present video devices of a model the rig's layouts name. Other cameras
    (a laptop's own) are left out."""
    models = {camera_model(device_id) for _name, _when, roles in layouts or CAMERA_LAYOUTS
              for device_ids in roles.values() for device_id in device_ids} - {None}
    found = []
    for index, moniker in enumerate(monikers):
        device_id = moniker_device_id(moniker)
        if device_id and camera_model(device_id) in models:
            found.append((index, device_id))
    return found


def directshow_cameras(monikers=None, *, guess=False, layouts=None):
    """Role -> (OpenCV DirectShow index, USB instance ID) for the bound cameras that are present.

    Two cameras of the same model can swap instance IDs: Windows numbers the one it finds first by its serial
    number, the other by its USB port, and identical cameras report the same serial. With guess=True (the roles
    are then checked on the pictures, see roles_from_view) a camera the layout does not name is still taken
    when exactly two cameras of the configured model are present, in whichever role is left over."""
    monikers = dshow_monikers() if monikers is None else monikers
    layouts = layouts or CAMERA_LAYOUTS
    roles = select_layout(lambda device_id: video_moniker(device_id) in monikers, layouts)
    found = {}
    for name, device_ids in roles.items():
        expected = {video_moniker(device_id): device_id for device_id in device_ids}
        matches = [(index, expected[moniker]) for index, moniker in enumerate(monikers) if moniker in expected]
        if len(matches) > 1:
            raise CameraFrameError(f"同时检测到多个匹配{CAMERA_LABELS[name]}视角的 USB 设备，无法确定相机。")
        if matches:
            found[name] = matches[0]
    if guess and len(found) < len(CAMERA_ROLES):
        same = same_model_cameras(monikers, layouts)
        indices = {index for index, _ in same}
        if len(same) == len(CAMERA_ROLES) and all(index in indices for index, _ in found.values()):
            rest = [camera for camera in same if camera[0] not in {index for index, _ in found.values()}]
            for name in CAMERA_ROLES:
                if name not in found:
                    found[name] = rest.pop(0)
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


def require_cameras(monikers=None, *, guess=False):
    found = directshow_cameras(monikers, guess=guess)
    missing = [CAMERA_LABELS[name] for name in CAMERA_ROLES if name not in found]
    if missing:
        raise CameraFrameError(f"未识别到已绑定的{'、'.join(missing)}相机，请检查 USB 连接。")
    return found


def view_reference_available():
    """The task has an overhead reference (task.yaml cameras.view_reference): roles can be told by the pictures."""
    try:
        from b601_view_alignment import has_reference
    except Exception:
        return False
    return has_reference()


def overhead_view(rgb, rotation, overhead_rotation):
    """A frame as the overhead camera would deliver it: BGR, turned from this camera's configured rotation to the
    overhead one (both clockwise degrees, as in the rig file)."""
    import cv2
    turns = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    turn = (int(overhead_rotation or 0) - int(rotation or 0)) % 360
    return cv2.rotate(bgr, turns[turn]) if turn in turns else bgr


def view_verdict(at_overhead, at_wrist):
    """'ok', 'swapped', 'neither' or 'both' from the overhead-reference reports (b601_view_alignment.alignment) of
    the cameras opened as overhead and as wrist. A report is valid only when a mark that is unique in the
    reference was found, which a wrist view is not expected to show."""
    overhead_ok = bool(at_overhead and at_overhead.get("valid"))
    wrist_ok = bool(at_wrist and at_wrist.get("valid"))
    if overhead_ok != wrist_ok:
        return "ok" if overhead_ok else "swapped"
    return "both" if overhead_ok else "neither"


def _best_score(report):
    return max((mark["score"] for mark in (report or {}).get("landmarks", [])), default=0.0)


def _fresh_frame(camera, wait_s=2.0):
    from time import sleep
    deadline = perf_counter() + wait_s
    while True:
        with camera.frame_lock:
            frame, stamp = camera.latest_frame, camera.latest_timestamp
        if frame is not None and stamp is not None and perf_counter() - stamp < 0.5:
            return frame.copy()
        if perf_counter() >= deadline:
            return None
        sleep(0.05)


def roles_from_view(cameras, configs, *, tries=6, pause_s=0.25):
    """(verdict, reports) for two open cameras: the one whose picture matches the task's overhead reference is the
    overhead camera. A few frames are tried so a passing hand or a settling exposure does not decide it."""
    from time import sleep
    from b601_view_alignment import alignment
    overhead_rotation = configs["overhead"].get("rotation", 0)
    verdict, reports = "neither", {}
    for attempt in range(tries):
        reports = {}
        for role in CAMERA_ROLES:
            frame = _fresh_frame(cameras[role])
            reports[role] = None if frame is None else alignment(
                overhead_view(frame, configs[role].get("rotation", 0), overhead_rotation))
        verdict = view_verdict(reports["overhead"], reports["wrist"])
        if verdict in ("ok", "swapped"):
            break
        if attempt + 1 < tries:
            sleep(pause_s)
    return verdict, reports


def view_problem(verdict, reports, indices):
    """What to tell the person when the pictures do not say which camera is which."""
    from b601_view_alignment import MATCH_MIN, REFERENCE
    scores = "，".join(f"{index} 号相机 {_best_score(reports.get(role)):.2f}" for role, index in indices.items())
    where = (f"（参考图 {REFERENCE.name}，标志匹配分数：{scores}；{MATCH_MIN:g} 以上、"
             "且认出的标志在参考图里独一无二才算对上）")
    if verdict == "both":
        return ("两台相机的画面都对得上俯视参考，分不出哪台是腕部" + where + "。可能两路拿到的是同一台相机"
                "（关掉 Windows「相机」等别的预览），或者腕部相机正对着垫子上的标志。")
    return ("两台相机的画面都对不上俯视参考，分不出哪台是俯视" + where + "。可能俯视相机被碰歪或挡住、灯没开，"
            "或者场景和参考图不一样了。到采集页「相机参数」看一眼两路画面，弄好再开始。")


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
def open_bound_cameras(*, optional_overhead=False, unsure="stop"):
    """Open the wrist and overhead cameras with their task settings.

    When the task has an overhead reference, which camera is which is decided on the pictures, not on the USB
    instance IDs (identical cameras swap those after a replug, a new port or a reboot): the camera whose picture
    matches the reference is the overhead one.

    The cameras are first opened as the rig file's IDs say. If the other camera matches, or neither does (with
    swapped IDs each camera also got the other one's fixed controls, and an overhead camera focused for the wrist
    distance can be too blurred to recognise), they are reopened the other way round and checked again. If that
    says the first way was right after all, they are reopened that way and checked once more. Every opening applies
    the controls of the role each camera is opened as. The other way round is handed out only when the pictures
    confirmed it on that opening. When the pictures still do not tell, a recorder (unsure="stop") stops with the
    reason; the live preview and the camera page (unsure="guess") open the cameras as the IDs say, unchecked, so
    the person can see what is wrong."""
    from lerobot.cameras.configs import Cv2Backends
    from lerobot.cameras.opencv.camera_opencv import OpenCVCamera
    from lerobot.cameras.opencv.configuration_opencv import OpenCVCameraConfig

    configs = camera_configs()
    check = view_reference_available()
    monikers = dshow_monikers()
    by_id = (directshow_cameras(monikers, guess=check) if optional_overhead
             else require_cameras(monikers, guess=check))
    found, way = by_id, "id"
    for attempt in (1, 2, 3):
        if attempt > 1:
            from time import sleep
            sleep(0.5)      # let DirectShow release the two devices before they are opened again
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
            now = dshow_monikers()      # the same device still at each opened index (other devices may come and go)
            if any(indices[name] >= len(now) or now[indices[name]] != monikers[indices[name]] for name in opened):
                raise CameraFrameError("相机列表在打开期间发生变化，请待 USB 连接稳定后重试。")
            if len(opened)==2 and duplicate_camera_views(cameras, configs):
                raise CameraFrameError("两路实际返回同一个机位。请关闭 Windows「相机」或其他 USB 预览，再重新读取。")
            how = "按 USB 设备 ID"
            if check and way == "reversed" and len(opened) < 2:
                # Only with optional_overhead: the camera now taken as overhead did not open, so this way round
                # cannot be checked on the pictures. It is handed out only when it has been checked.
                problem = ("换过来重新打开时有一台相机没打开，没法按画面核对哪台是俯视。请等几秒再试；"
                           "还不行就把两台相机的 USB 线拔下重插。")
                if unsure != "guess":
                    raise CameraFrameError(problem)
                print(problem + "先按 USB 设备 ID 显示画面；录制程序这时会停下。", flush=True)
                found, way, check = by_id, "id", False
                continue
            if check and len(opened) == 2:
                verdict, reports = roles_from_view(cameras, configs)
                if verdict == "ok":
                    how = "按画面认出俯视和腕部"
                elif attempt == 1 and verdict in ("swapped", "neither"):
                    print({"swapped": "两台相机的编号和配置里的对调了（同型号相机拔插、换口、重启后会这样），"
                                      "按画面换过来重新打开。",
                           "neither": "按编号打开的两台都对不上俯视参考。可能编号对调了、两台的相机参数也跟着装反"
                                      "（俯视那台用了腕部的对焦），换过来重新打开再看一次。"}[verdict], flush=True)
                    found, way = {"wrist": by_id["overhead"], "overhead": by_id["wrist"]}, "reversed"
                    continue
                elif attempt == 2 and verdict == "swapped":
                    print("反过来开以后，对得上俯视参考的是当腕部打开的那台，说明按编号的开法本来是对的、第一次没比上。"
                          "按编号重新打开再看一次。", flush=True)
                    found, way = by_id, "id"
                    continue
                else:
                    if verdict == "swapped":    # only on the third opening: the two ways keep contradicting
                        problem = ("两台相机正着、反着开，对得上俯视参考的那台前后不一致（可能有东西挡着或光线在变），"
                                   "请检查相机后重试。")
                    else:
                        problem = ("正着、反着各开了一次，" if attempt > 1 else "") + view_problem(verdict, reports, indices)
                    if unsure != "guess":
                        raise CameraFrameError(problem)
                    print(problem + "先按 USB 设备 ID 显示画面；录制程序这时会停下。", flush=True)
                    if way != "id":     # show what that says: the cameras as the IDs say, with their controls
                        found, way, check = by_id, "id", False
                        continue
            print(f"相机已{how}打开。" + "、".join(
                f"{CAMERA_LABELS[name]} {indices[name]} 号" for name in opened
            ) + "。", flush=True)
            yield cameras
            return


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
