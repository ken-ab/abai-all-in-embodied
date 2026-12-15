"""Keep the two cameras' pictures as bright as in the reference recordings.

The policy sees pixels, not control values. The light on the bench changes (daylight can be less than
half of an evening with the lamps on and curtains shut), so before each take, with the
arm at the start pose, the recorder measures fixed regions (camera-brightness.json) and sets exposure
and a little gain until they match. On the UGREEN cameras:
- one exposure step doubles the light and scales every region alike (table and black mat together);
- gain brightens the white table faster than the black mat, so it changes the contrast. Gain only tops
  up after exposure, at most GAIN_MAX.
The chosen values are kept in camera-brightness-current.json, which open_bound_cameras applies on top
of the task's camera-controls.yaml, so the preview shows the same picture. The targets belong to the
task (task.yaml cameras.brightness_targets); the current values are run state (state/<task>/).

python b601_camera_brightness.py           calibrate now (cameras must be free; arm at the start pose)
python b601_camera_brightness.py --check   only measure
"""

from datetime import datetime
import json
from pathlib import Path
from time import perf_counter, sleep

import cv2
import numpy as np

from b601_task import current_task

HERE = Path(__file__).resolve().parent
TARGET_FILE = current_task().brightness_targets_file     # None or missing: no calibration
CURRENT_FILE = current_task().brightness_current_file
EXPOSURE_RANGE = (-8, -5)   # DirectShow log2 seconds; -4 (62 ms) does not fit a 30 fps frame
GAIN_MAX = 30
GAIN_SLOPE = 0.016          # +1 gain ~ +1.6 % picture level (both cameras)
RECHECK_OFF = 0.05          # before a take: recalibrate when the picture is off by more than this
ALERT_OFF = 0.10            # 现场采集页 warns above this
DONE_OFF = 0.02             # calibration goal
SETTLE_S = 0.35             # the camera applies a new value within a few frames
SAMPLE_FRAMES = 6
UNSTEADY = 0.04             # per-frame ratios spreading more than this: something moves in view
LABELS = {"wrist": "腕部", "overhead": "俯视"}


def regions(role):
    spec = json.loads(TARGET_FILE.read_text(encoding="utf-8"))
    return [(tuple(r["box"]), float(r["level"])) for r in spec["regions"][role]]


def has_targets():
    return TARGET_FILE is not None and TARGET_FILE.is_file()


def picture_ratio(gray, role, boxes=None):
    """Median over the regions of (level now / target level). 1.0 = as bright as the reference."""
    boxes = boxes or regions(role)
    if gray.shape[:2] != (480, 640):
        gray = cv2.resize(gray, (640, 480), interpolation=cv2.INTER_AREA)
    return float(np.median([gray[y0:y1, x0:x1].mean() / level for (x0, y0, x1, y1), level in boxes]))


def load_current():
    if not CURRENT_FILE.is_file():
        return {}
    try:
        data = json.loads(CURRENT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {role: {"exposure": int(v["exposure"]), "gain": int(v["gain"])}
            for role, v in data.get("cameras", {}).items()}


def calibrated_controls(role):
    """{"exposure", "gain"} from the last calibration, or {} when there is none."""
    return load_current().get(role, {}) if has_targets() else {}


def save_current(results):
    data = {"note": "自动亮度校准的结果（b601_camera_brightness.py）。打开相机时叠加在任务的 camera-controls.yaml 上。",
            "cameras": {}}
    if CURRENT_FILE.is_file():
        try:
            data["cameras"] = json.loads(CURRENT_FILE.read_text(encoding="utf-8")).get("cameras", {})
        except (OSError, ValueError):
            pass
    for role, result in results.items():
        data["cameras"][role] = {"exposure": result["exposure"], "gain": result["gain"],
                                 "ratio": round(result["ratio"], 3), "time": datetime.now().isoformat(timespec="seconds")}
    CURRENT_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = CURRENT_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(CURRENT_FILE)


def camera_meter(camera, role):
    """measure() for a lerobot OpenCVCamera: wait for frames taken after now+SETTLE_S, return the ratio."""
    boxes = regions(role)

    def measure():
        for _ in range(3):
            after = perf_counter() + SETTLE_S
            ratios, seen = [], None
            deadline = after + 2.0
            while len(ratios) < SAMPLE_FRAMES:
                if perf_counter() > deadline:
                    raise RuntimeError(f"{LABELS[role]}相机校准时没有新画面")
                with camera.frame_lock:
                    rgb, stamp = camera.latest_frame, camera.latest_timestamp
                if rgb is not None and stamp is not None and stamp >= after and stamp != seen:
                    seen = stamp
                    ratios.append(picture_ratio(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), role, boxes))
                sleep(0.01)
            if max(ratios) - min(ratios) <= UNSTEADY:
                break
        return float(np.median(ratios))
    return measure


def calibrate(handle, measure, start_exposure=-6):
    """Longest exposure (<= -5) not brighter than the target at gain 0, then gain up to the target."""
    def at(exposure, gain):
        handle.set("exposure", exposure)
        handle.set("gain", gain)
        return measure()

    low, high = EXPOSURE_RANGE
    exposure = min(max(int(start_exposure), low), high)
    ratio = at(exposure, 0)
    while ratio > 1 + DONE_OFF and exposure > low:
        exposure -= 1
        ratio = at(exposure, 0)
    while ratio < 1 - DONE_OFF and exposure < high:
        brighter = at(exposure + 1, 0)
        if brighter > 1 + DONE_OFF:
            ratio = at(exposure, 0)
            break
        exposure, ratio = exposure + 1, brighter
    gain = 0
    if ratio < 1 - DONE_OFF:
        below, above = (0, ratio), None
        gain = min(GAIN_MAX, round((1 / ratio - 1) / GAIN_SLOPE))
        for _ in range(5):
            ratio = at(exposure, gain)
            if abs(ratio - 1) <= DONE_OFF:
                break
            if ratio < 1:
                below = (gain, ratio)
            else:
                above = (gain, ratio)
            if below[0] >= GAIN_MAX:
                break                       # the light is too low even at the limit
            if above is None:
                base = below[1] / (1 + GAIN_SLOPE * below[0])
                guess = round((1 / base - 1) / GAIN_SLOPE)
            else:
                guess = round(below[0] + (1 - below[1]) * (above[0] - below[0]) / (above[1] - below[1]))
            top = GAIN_MAX if above is None else above[0] - 1
            guess = min(max(guess, below[0] + 1), top)
            if guess <= below[0] or guess == gain:
                # Neighbouring gains bracket the target: keep the closer one.
                if above is not None and abs(above[1] - 1) < abs(below[1] - 1):
                    gain, ratio = above
                else:
                    gain, ratio = below
                ratio = at(exposure, gain)
                break
            gain = guess
    return {"exposure": exposure, "gain": gain, "ratio": ratio}


def describe(role, result, *, changed):
    off = (result["ratio"] - 1) * 100
    text = f"{LABELS[role]} {off:+.0f}%（曝光 {result['exposure']}，增益 {result['gain']}）"
    if changed and abs(result["ratio"] - 1) > ALERT_OFF:
        text += "，调到头也补不齐，请检查灯光"
    return text


def ensure(cameras, roles=("overhead", "wrist"), *, force=False):
    """Before a take: measure; recalibrate the cameras that are off by more than RECHECK_OFF.

    Returns {role: {"exposure", "gain", "ratio", "recalibrated"}} for the per-episode record."""
    from b601_camera_controls import CameraControls
    from b601_view_feed import try_lock

    if not has_targets():
        return {}
    current = load_current()
    results, changed = {}, {}
    busy = try_lock("brightness")          # the page holds its alert while this is held
    try:
        for role in roles:
            camera = cameras.get(role)
            device_id = getattr(camera, "device_id", None)
            if camera is None or device_id is None:
                continue
            measure = camera_meter(camera, role)
            locked = getattr(camera, "locked_controls", None) or {}
            settings = current.get(role) or {"exposure": int(locked.get("exposure", -6)), "gain": int(locked.get("gain", 0))}
            ratio = measure()
            if not force and abs(ratio - 1) <= RECHECK_OFF:
                results[role] = {**settings, "ratio": ratio, "recalibrated": False}
                continue
            if len(changed) == 0:
                print(f"正在校准相机亮度（{LABELS[role]}画面偏{'暗' if ratio < 1 else '亮'} {abs(ratio - 1) * 100:.0f}%），"
                      "请勿遮挡镜头……", flush=True)
            with CameraControls(device_id) as handle:
                result = calibrate(handle, measure, settings["exposure"])
            if getattr(camera, "locked_controls", None) is not None:
                camera.locked_controls.update(exposure=result["exposure"], gain=result["gain"])
            changed[role] = result
            results[role] = {**result, "recalibrated": True}
    finally:
        if busy is not None:
            busy.close()
    if changed:
        save_current(changed)
        print("亮度校准完成：" + "；".join(describe(role, results[role], changed=role in changed)
                                     for role in results), flush=True)
    elif results:
        print("相机亮度正常：" + "；".join(describe(role, results[role], changed=False) for role in results), flush=True)
    return results


def main():
    import argparse
    from rebot_capture import open_bound_cameras
    from b601_view_feed import recording_devices

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only measure, change nothing")
    args = parser.parse_args()
    with recording_devices(), open_bound_cameras() as cameras:
        sleep(1.0)
        if args.check:
            for role, camera in cameras.items():
                ratio = camera_meter(camera, role)()
                print(f"{LABELS[role]}：{(ratio - 1) * 100:+.1f}%（目标 ±{ALERT_OFF * 100:.0f}% 内算正常）")
        else:
            ensure(cameras, force=True)


if __name__ == "__main__":
    main()
