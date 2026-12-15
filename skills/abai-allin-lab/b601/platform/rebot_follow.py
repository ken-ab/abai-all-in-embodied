"""Interactive two-camera LeRobot recording for the Windows B601-RS setup."""

import argparse
import csv
import ctypes
import logging
import math
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import perf_counter, sleep, time_ns
from unittest.mock import patch

from b601_keys import KEYS
from b601_parent_watch import watch_web_parent
from b601_task import current_rig, current_task
from rebot_capture import (
    EpisodeWriter, FollowerReadError, camera_frames, connect_cameras, open_dataset,
    preserve_interrupted_episode, write_fault_log,
)

JOINTS = (
    "shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex",
    "wrist_yaw", "wrist_roll", "gripper",
)
TELEMETRY_COLUMNS = (
    "frame_index", "unix_time_ns", "cycle_s", "leader_read_s", "follower_read_s", "send_done_s",
    "wrist_frame_s", "overhead_frame_s", "overhead_valid",
    *(f"J{index}_{field}" for field in (
        "leader_raw_deg", "leader_used_deg", "leader_reliable", "requested_motor_deg",
        "sent_motor_deg", "follower_deg", "follower_deg_s", "follower_torque_nm",
    ) for index in range(1, len(JOINTS) + 1)),
    "position_poll_joint", "position_poll_ms",
    *(f"J{index}_{field}" for field in (
        "cached_status_code", "cached_can_arbitration_id", "cached_mos_temp_c",
    ) for index in range(1, len(JOINTS) + 1)),
)
FPS = 25
PERIOD = 1 / FPS
START_DRIFT_DEG = 1.0
REQUEST_TIMEOUT_MS = 150
MECH_POS_REGISTER = 0x7019
# RobStride type 21 fault bits, as exposed by the MotorBridge cache.
DRIVE_FAULT_BITS = {
    0: "过温", 1: "驱动故障", 2: "欠压", 3: "过压", 4: "B 相过流",
    5: "C 相过流", 7: "编码器未标定", 8: "硬件 ID 故障",
    9: "位置初始化故障", 14: "堵转过载", 16: "A 相过流",
}
ESCAPE = "\x1b"
RETURN_ARM_DEG_S = 8.0
RETURN_GRIPPER_DEG_S = 24.0
# The same reference is used throughout a batch. A released joint can settle
# slightly away from the position it held under torque.
RETURN_TOLERANCE_DEG = (1.5, 3.0)  # Arm joints, then the gripper motor.
START_TOLERANCE_DEG = (3.0, 6.0)
RETURN_STILL_DEG = 0.35
RETURN_SETTLE_S = 0.4
RETURN_WAIT_STILL_S = 2.5
# After Q the arm rarely sits on its last command: position control sags under gravity and the part may be
# pressed into something, 4-5 deg on J2/J3. A limit tighter than that would disable the arm (it drops)
# after every such Q. The return starts from the hold command when every arm joint is within the return's
# own tracking limit (RETURN_TRACK_DEG); farther off (blocked), the command first slides onto the measured pose.
REANCHOR_S = 0.5
# Rule: the follower is released only in an emergency (Esc, a motor's own overheat
# protection), or at the start pose where it rests. Any other trouble under torque - a joint that does not
# follow, a return that does not settle, a read error, a camera/recording/policy error - stops it where it is,
# powered, and waits for Enter (retry the return from there) or Esc.
POWERED_RANGE_MARGIN_DEG = 10.0
BLOCKED_DEG = 6.0   # more off its command than the largest gravity sag (~5 deg): something holds the joint
# Return path: two linear stages at the Seeed safe_zero rate.
# The J2 waypoint depends on the fixture height: task.yaml return_path.j2_waypoint_deg.
TASK = current_task()
RIG = current_rig()
TASK_RETURN_J2_DEG = float(TASK.return_path.j2_waypoint_deg)
RETURN_STEP_DEG, RETURN_STEP_S = 0.5, 0.02   # 25 deg/s, linear, as safe_zero
RETURN_TRACK_DEG = (8.0, 15.0)               # stop if a joint lags its return target by more than this
RETURN_SETTLE_TIMEOUT_S = 5.0
# After Q the follower keeps its last command until it has caught up, then returns under torque.
HOLD_SETTLE_S = 0.2
HOLD_SETTLE_TIMEOUT_S = 2.0
# Gripper motor degrees between command and position that mean a part blocks it (empty: about 1 deg).
GRIP_BLOCKED_DEG = 6.0
DEFAULT_TASK = TASK.instruction   # the instruction of the selected task (task.yaml)
# Following is relative: closing the leader ring only brings the follower gripper back to where it
# started. A batch must therefore start with both closed, or the gripper can never close on the part
# (a start with the jaws open shifts the whole range by that much).
FOLLOWER_GRIPPER_CLOSED_DEG = 15.0   # measured closed: 3.7-5 deg; friction can leave the jaws near 10
LEADER_RING_CLOSED_DEG = 5.0         # measured closed: about 0.4 deg
# Start gesture (open the ring, then close it). A closed ring rests at 0.4-0.8 deg and reads down to
# -0.3 deg when squeezed, so "closed again" is one-sided: back at or below where it
# was at Enter (+0.8), and never stricter than a normal resting ring. A two-sided window around the
# reading at Enter hangs the take when that reading was a squeeze or a not-quite-shut ring.
LEADER_RING_REST_DEG = 1.0
RING_CLOSE_MARGIN_DEG = 0.8
RING_OPEN_DEG = 1.5                  # opened = this far above the "closed again" threshold
# Task start pose (motor degrees) chosen by the operator; every batch starts and returns here.
# No file: the first take of a batch sets the pose for that batch.
START_POSE_FILE = TASK.start_pose_file
# A released wrist settles by gravity and friction: after a return J5 and J6 can rest 4-8 deg away from
# the target, and a 3 deg start check would refuse every take. Checks of a released arm
# allow this much on these joints.
RELEASED_SETTLE_DEG = {"wrist_yaw": 10.0, "wrist_roll": 10.0}
PCAN_DIR = RIG.runtime_dir() / "pcan/x64"
# The CH340 COM number changes with the USB port: rig leader.port, or B601_LEADER_PORT.
LEADER_PORT = RIG.leader_port()


@dataclass
class Take:
    frames: int = 0
    missing_frames: int = 0
    start_pose: dict[str, float] | None = None
    stop_key: str | None = None
    last_sent: dict[str, float] | None = None  # Motor-degree targets of the last command, if still powered.


class StartPoseNotReady(RuntimeError):
    """The follower is outside the pose needed to start another take."""


class TakeNotStarted(StartPoseNotReady):
    """Something other than the pose kept the take from starting (e.g. no policy reply); retry with Enter."""


class StartPoseOutOfRange(StartPoseNotReady):
    def __init__(self, joint, angle, lower, upper):
        super().__init__(f"从臂 {joint} 实测 {angle:+.2f}°，超出起始行程 {lower:g}° 到 {upper:g}°（容差 {START_DRIFT_DEG:g}°）。")
        self.recording_context = {
            "stage": "check_start_pose", "frame_index": None, "detected_unix_ns": time_ns(),
            "joint": joint, "angle_deg": angle, "limits_deg": [lower, upper], "tolerance_deg": START_DRIFT_DEG,
        }


class ReturnPoseOutOfRange(RuntimeError):
    def __init__(self, joint, angle):
        super().__init__(f"{joint} 实际位置 {angle:+.2f}° 超出原有行程。")
        self.recording_context = {
            "stage": "return_to_start", "frame_index": None, "detected_unix_ns": time_ns(),
            "joint": joint, "angle_deg": angle,
        }


class FollowerSilent(RuntimeError):
    """Not one follower motor answered, and this program never enabled them."""


class MotorPower:
    def __init__(self, follower, *, needs_disable=True):
        self.follower = follower
        self.needs_disable = needs_disable
        self.last_disable = None
        self.ever_enabled = False   # nothing was powered by this program yet

    def enable(self, *, returning=False, stop_check=None):
        # An enable failure can leave some axes on, so arm cleanup first.
        self.last_disable = None
        self.ever_enabled = True
        if returning:
            check_stop = return_stop_check if stop_check is None else stop_check
            for joint in JOINTS:
                check_stop()
                self.needs_disable = True
                self.follower.motors[joint].enable()
        else:
            self.needs_disable = True
            self.follower.bus.enable_all()

    def disable(self):
        if self.needs_disable:
            result = {"started_unix_ns": time_ns(), "joints": []}
            self.last_disable = result
            try:
                disable_motors(self.follower, result["joints"], ever_enabled=self.ever_enabled)
                self.needs_disable = False
            finally:
                result["finished_unix_ns"] = time_ns()
                result["all_acknowledged"] = not self.needs_disable


def read_leader(leader):
    samples = {}
    for joint in JOINTS:
        sample = leader.bus.read_angle(leader.config.joint_ids[joint])
        if not math.isfinite(sample.raw_deg) or not math.isfinite(sample.filtered_deg):
            raise RuntimeError(f"主臂 {joint} 读数无效")
        samples[joint] = sample
    return samples


def read_follower_joint(follower, joint, *, timeout_ms=REQUEST_TIMEOUT_MS):
    can_id, host_id = follower.config.motor_can_ids[joint]
    motor = follower.motors[joint]
    started = time_ns()
    try:
        angle = math.degrees(motor.robstride_get_param_f32_host_id(MECH_POS_REGISTER, host_id, timeout_ms))
        if not math.isfinite(angle):
            raise ValueError("收到无效角度")
        return angle
    except Exception as exc:
        label = joint_label(joint)
        raise FollowerReadError(f"从臂 {label}（CAN ID {can_id}）位置读取失败：{exc}", {
            "joint": label,
            "motor_can_id": can_id,
            "host_id": f"0x{host_id:02X}",
            "parameter": f"0x{MECH_POS_REGISTER:04X}",
            "timeout_ms": timeout_ms,
            "started_unix_ns": started,
            "failed_unix_ns": time_ns(),
        }) from exc


def read_follower(follower):
    return {joint: read_follower_joint(follower, joint) for joint in JOINTS}


def read_stop_key():
    # Keys come from a background reader: polling the console here stalled the loop (b601_keys.py).
    stop_key = None
    for key in KEYS.take():
        if key == ESCAPE:
            stop_key = ESCAPE
        elif key.lower() == "q" and stop_key is None:
            stop_key = "q"
    return stop_key


def silent_follower(count):
    return FollowerSilent(
        f"从臂 {count} 个电机都没有回包（CAN 适配器正常）。本次程序还没给电机上过电，从臂不会动。"
        "请检查：① 从臂电源是否打开、急停是否松开；② 地上 XT30 电源/信号分离板插头是否插到底"
        "（这个插头容易松）。检查后在网页重新点「开始采集」。")


def disable_motors(follower, results, *, ever_enabled=True):
    errors = []
    for joint, motor in follower.motors.items():
        result = {"joint": joint_label(joint), "started_unix_ns": time_ns()}
        results.append(result)
        try:
            motor.disable()
        except Exception as exc:
            errors.append(f"{joint}: {exc}")
            result.update(acknowledged=False, error=str(exc))
        else:
            result["acknowledged"] = True
        finally:
            result["finished_unix_ns"] = time_ns()
    if errors:
        if not ever_enabled and len(errors) == len(follower.motors):
            # The check every connection starts with: no motor answered, and none was ever enabled here.
            raise silent_follower(len(errors))
        print("失能未能全部确认，请立即使用物理急停或断电。", flush=True)
        raise RuntimeError("从臂失能回包异常：" + "; ".join(errors))


def describe_fault(power, error, stage, episode_index):
    errors, contexts, request = [], [], None
    seen = set()
    cause = error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        errors.append({"type": type(cause).__name__, "message": str(cause),
                       "notes": getattr(cause, "__notes__", [])})
        if context := getattr(cause, "recording_context", None):
            contexts.append(context)
        if isinstance(cause, FollowerReadError):
            request = cause.request
        cause = cause.__cause__ or cause.__context__

    if contexts:
        failure = min(contexts, key=lambda item: item["detected_unix_ns"])
    else:
        failure = {"stage": stage, "frame_index": None,
                   "detected_unix_ns": request["failed_unix_ns"] if request else time_ns()}
    detected_at = datetime.fromtimestamp(failure["detected_unix_ns"] / 1e9).astimezone()
    failure = dict(failure, local_time=detected_at.isoformat(timespec="milliseconds"))

    # This MotorBridge getter reads the last received fault frame from memory.
    fault_words = {}
    for joint, motor in power.follower.motors.items():
        label = joint_label(joint)
        try:
            raw, warning = motor.robstride_get_fault_report()
            fault_words[label] = {
                "fault_raw": raw,
                "warning_raw": warning,
                "faults": [name for bit, name in DRIVE_FAULT_BITS.items() if raw & (1 << bit)],
            }
        except Exception as exc:
            fault_words[label] = {"read_error": str(exc)}

    return {
        "episode_index": episode_index,
        "failure": failure,
        "motor_position_request": request,
        "exceptions": errors,
        "latest_disable_attempt": power.last_disable,
        "cached_drive_fault_reports": fault_words,
        "feedback_note": "状态与故障字来自 SDK 缓存。故障字全零也可能是没有收到过故障帧。",
    }


def disable_and_close(power):
    follower = power.follower
    bus = follower.bus
    try:
        power.disable()
    finally:
        try:
            for motor in follower.motors.values():
                motor.close()
        finally:
            try:
                bus.close()
            finally:
                # Prevent the base class destructor from disconnecting a closed bus.
                follower.bus = None


RECORDER_SCRIPTS = ("rebot_follow.py", "b601_teach.py", "b601_rollout.py")


def other_recorders():
    """'PID 1234 b601_rollout.py（folder）' for every other running recorder (this process and its launcher excluded)."""
    import psutil
    mine = {os.getpid()}
    try:
        mine.update(p.pid for p in psutil.Process().parents())
    except psutil.Error:
        pass
    found = []
    for process in psutil.process_iter(["name", "pid"]):
        if (process.info["name"] or "").lower() != "python.exe" or process.info["pid"] in mine:
            continue
        try:
            script = next((a for a in process.cmdline()[1:] if a.lower().endswith(RECORDER_SCRIPTS)), None)
            # The venv launcher and the interpreter it starts share argv: list the interpreter only.
            if script and not any(c.name().lower() == "python.exe" for c in process.children()):
                found.append(f"PID {process.info['pid']} {Path(script).name}（{Path(script).parent}）")
        except (OSError, psutil.Error):
            continue
    return found


def can_busy_hint(exc):
    """PCAN_ERROR_INITIALIZE (0x04000000) means the CAN channel is already open, usually by another recorder
    that is still running (e.g. one whose capture page was closed). The error with that said, or None."""
    text = str(exc)
    if "PCAN" not in text or ("INITIALIZE" not in text.upper() and "0x04000000" not in text):
        return None
    others = other_recorders()
    return RuntimeError(f"{text}。可能有另一个采集程序还占着 CAN"
                        + (f"，还在运行的有：{'；'.join(others)}" if others else "")
                        + "。先到它的窗口按 Q 正常结束，从臂会带力回起始位。它没反应、或者找不到窗口时，不要直接关窗口，"
                          "也不要在任务管理器里结束它：程序被强行结束后，电机可能还带着力停在原处。"
                          "先用手扶住从臂，按急停或断开从臂电源，再结束那个程序。")


def first_pose(follower):
    """Every joint angle, by parameter reads that leave the motors as they are (powered or not)."""
    pose, errors = {}, {}
    for joint in JOINTS:
        try:
            pose[joint] = read_follower_joint(follower, joint)
        except FollowerReadError as exc:
            errors[joint] = exc
    if len(errors) == len(JOINTS):
        raise silent_follower(len(errors))
    if errors:
        raise RuntimeError(f"从臂 {'、'.join(joint_label(joint) for joint in errors)} 没有回包，读不出从臂停在哪里。"
                           "程序没有发断力指令，从臂保持原样；它要是悬着，先用手扶住再按急停。"
                           ) from next(iter(errors.values()))
    return pose


def not_resting(pose):
    """None when the arm reads at the saved start pose, where it lies on its own; otherwise what is off."""
    reference = load_start_pose()
    if reference is None:
        return "这个任务还没有保存起始位，程序看不出从臂有没有放稳"
    # The jaws never decide whether the arm falls.
    joint = outside_pose_tolerance(dict(pose, gripper=reference["gripper"]), reference, START_TOLERANCE_DEG,
                                   released=True)
    if joint is None:
        return None
    return f"从臂不在起始位（{joint_label(joint)} 差 {pose[joint] - reference[joint]:+.1f}°）"


def confirm_release(follower):
    """Before the first disable of a session. A recorder that was killed leaves the motors powered on their last
    command, so the arm may be hanging there and a disable drops it. At the start pose it rests on its own;
    anywhere else a person holds it first. Q (also what b601_parent_watch presses) ends without touching it."""
    reason = not_resting(first_pose(follower))
    if reason is None:
        return
    if not sys.stdin.isatty():
        raise RuntimeError(f"{reason}。连接时要先断力，从臂如果还带着力悬在那里就会落下。"
                           "程序没有碰从臂；请在终端里运行，好先扶住它再确认。")
    print(f"注意：{reason}。它可能是上次程序没有正常结束、还带着力悬在那里，一断力就会落下。", flush=True)
    with KEYS.paused():
        entered = input("先用手托住从臂小臂，扶稳后按 Enter 断力，再慢慢放下；不想断力就输入 Q 后回车结束。\n").strip()
    if entered:
        raise RuntimeError("没有断力，从臂保持原样。")


@contextmanager
def connect_follower_disabled(*, gravity=False, read_only=False):
    """Connect the B601 for feedback with torque disabled, without opening the leader.

    An arm that is not at its start pose is only disabled after a person confirms holding it (confirm_release).
    read_only=True never sends an enable or a disable, neither on connecting nor on closing (--check).
    gravity=True turns on the plugin's own gravity feedforward (official URDF model): every
    send_action then adds the gravity torque and uses the gravity_mit_kp/kd gains."""
    dll = PCAN_DIR / "PCANBasic.dll"
    if not dll.is_file():
        raise RuntimeError(f"找不到 PCAN 驱动：{dll}")
    os.environ["PATH"] = str(PCAN_DIR) + os.pathsep + os.environ.get("PATH", "")
    ctypes.WinDLL(str(dll), winmode=0)

    from lerobot_robot_seeed_b601.config_seeed_b601_rs_follower import SeeedB601RSFollowerConfig
    from lerobot_robot_seeed_b601.seeed_b601_rs_follower import SeeedB601RSFollower

    follower = SeeedB601RSFollower(SeeedB601RSFollowerConfig(
        port=RIG.follower.port, can_adapter="socketcan", id=RIG.follower.id, gravity_compensation=gravity,
    ))
    power = MotorPower(follower, needs_disable=False)   # closing sends no disable until this program owns the power
    follower._skip_safe_zero_on_disconnect = True
    if set(follower.calibration) != set(JOINTS):
        raise RuntimeError("未找到从臂完整的标定文件，请核对设备 ID 和现有标定。")
    if set(follower.config.joint_directions) != set(JOINTS):
        raise RuntimeError("从臂的关节映射与本项目配置不一致。")

    def keep_follower_disabled():
        if read_only:
            first_pose(follower)
        else:
            confirm_release(follower)
            power.needs_disable = True
            power.disable()
        for joint, motor in follower.motors.items():
            if motor.robstride_get_param_i8(0x7005, REQUEST_TIMEOUT_MS) != 0:
                raise RuntimeError(f"从臂 {joint} 不在 MIT 模式，请核对电机配置。")

    try:
        with patch.object(follower, "configure", keep_follower_disabled):
            try:
                follower.connect(calibrate=False)
            except Exception as exc:
                hint = can_busy_hint(exc)
                if hint is None:
                    raise
                raise hint from exc
        # Constant, moderate squeeze whenever the jaws close (the plugin's cap squeezed at up to 2.9 N·m).
        from b601_gripper import install as install_soft_grip
        install_soft_grip(follower)
        yield power
    finally:
        if follower.bus is not None:
            disable_and_close(power)


@contextmanager
def connect_disabled(*, read_only=False):
    from lerobot_teleoperator_rebot_arm_102.config_rebot_arm_102_leader import RebotArm102LeaderConfig
    from lerobot_teleoperator_rebot_arm_102.rebot_arm_102_leader import RebotArm102Leader

    leader = RebotArm102Leader(RebotArm102LeaderConfig(
        port=LEADER_PORT, baudrate=int(RIG.leader.baudrate), id=RIG.leader.id,
    ))
    if not leader.is_calibrated:
        raise RuntimeError("未找到主臂完整的标定文件，请核对设备 ID 和现有标定。")
    if set(leader.config.joint_ids) != set(JOINTS):
        raise RuntimeError("主臂的关节映射与本项目配置不一致。")

    try:
        # Relative following uses fresh angles and needs no writes to the passive leader.
        with patch.object(leader, "configure", lambda: None):
            leader.connect(calibrate=False)
        with connect_follower_disabled(read_only=read_only) as power:
            yield leader, power
    finally:
        if leader.is_connected:
            leader.disconnect()


def leader_plugged_in():
    from serial.tools import list_ports
    return LEADER_PORT.upper() in {port.device.upper() for port in list_ports.comports() if port.vid == 0x1A86}   # CH340


@contextmanager
def connect_for_check():
    """(leader, power), read only. Hand-guided teaching needs no leader: without one, the follower alone."""
    if leader_plugged_in():
        with connect_disabled(read_only=True) as arms:
            yield arms
    else:
        print(f"没找到主臂（{LEADER_PORT}），只查从臂和相机。", flush=True)
        with connect_follower_disabled(read_only=True) as power:
            yield None, power


def ring_thresholds(closed_angle):
    """(closed again at or below, opened at or above), in leader ring degrees."""
    closed = math.remainder(closed_angle, 360.0)
    close_at = min(max(closed, LEADER_RING_REST_DEG) + RING_CLOSE_MARGIN_DEG, LEADER_RING_CLOSED_DEG)
    return close_at, close_at + RING_OPEN_DEG


def wait_for_ring(leader, closed_angle):
    close_at, open_at = ring_thresholds(closed_angle)
    opened_since = None
    opened = False
    while not read_stop_key():
        start = perf_counter()
        ring = math.remainder(read_leader(leader)["gripper"].filtered_deg, 360.0)
        if opened:
            if ring <= close_at:
                return True
        elif ring >= open_at:
            if opened_since is None:
                opened_since = perf_counter()
            elif perf_counter() - opened_since >= 0.45:
                opened = True
                print("指环动作已读到，合回后开始采集。", flush=True)
        else:
            opened_since = None
        sleep(max(0.0, PERIOD - (perf_counter() - start)))
    return False


def clamp(value, lower, upper):
    return min(upper, max(lower, value))


def joint_label(joint):
    return f"J{JOINTS.index(joint) + 1}"


def outside_pose_tolerance(pose, reference, tolerance_deg=RETURN_TOLERANCE_DEG, *, released=False):
    arm_tolerance, gripper_tolerance = tolerance_deg
    for joint in JOINTS:
        tolerance = gripper_tolerance if joint == "gripper" else arm_tolerance
        if released:
            tolerance = max(tolerance, RELEASED_SETTLE_DEG.get(joint, 0.0))
        if abs(pose[joint] - reference[joint]) > tolerance:
            return joint
    return None


def load_start_pose():
    """The saved project start pose, or None to use the first take's pose as before."""
    if START_POSE_FILE is None or not START_POSE_FILE.is_file():
        return None
    import json
    pose = json.loads(START_POSE_FILE.read_text(encoding="utf-8"))["pose_deg"]
    if set(pose) != set(JOINTS):
        raise RuntimeError(f"{START_POSE_FILE.name} 的关节和本项目不一致。")
    return {joint: float(pose[joint]) for joint in JOINTS}


def normalise_task(text):
    """Treat case, spacing and a missing final period as the same instruction."""
    return " ".join(text.split()).rstrip(".").casefold()


def check_start_pose(pose, reference, *, tolerance_deg=START_TOLERANCE_DEG):
    if reference is not None and (joint := outside_pose_tolerance(pose, reference, tolerance_deg, released=True)):
        offset = pose[joint] - reference[joint]
        raise StartPoseNotReady(f"{joint_label(joint)} 比本批起始位偏 {offset:+.2f}°。")


def check_grippers_closed(follower_pose, leader_samples):
    gripper = follower_pose["gripper"]
    if gripper > FOLLOWER_GRIPPER_CLOSED_DEG:
        raise StartPoseNotReady(f"从臂夹爪没有合拢（J7 实测 {gripper:.1f}°，要小于 {FOLLOWER_GRIPPER_CLOSED_DEG:g}°）。"
                                "请先用手把从臂夹爪合上。")
    ring = leader_samples["gripper"].filtered_deg
    if ring > LEADER_RING_CLOSED_DEG:
        raise StartPoseNotReady(f"主臂白色指环没有合到底（实测 {ring:.1f}°，要小于 {LEADER_RING_CLOSED_DEG:g}°）。"
                                "请先把指环合到底。")


def checked_start_origin(pose, limits):
    origin = {}
    for joint in JOINTS:
        angle = pose[joint]
        lower, upper = limits[joint]
        target = clamp(angle, lower, upper)
        if abs(angle - target) > START_DRIFT_DEG:
            raise StartPoseOutOfRange(joint_label(joint), angle, lower, upper)
        origin[joint] = target
    return origin


def return_stop_check():
    # Q may repeat while it is held down to save. Esc is the separate cancel key.
    if read_stop_key() == ESCAPE:
        raise KeyboardInterrupt


def read_return_pose(follower, *, stop_check=return_stop_check, margin_deg=START_DRIFT_DEG):
    """margin_deg: how far past its travel a joint may read. 1 deg for a released arm about to be powered (a
    joint further out would jump onto its limit); POWERED_RANGE_MARGIN_DEG while the arm is already held,
    since its command is inside the travel anyway (hand guiding can leave a joint a degree or two past its
    limit, and a 1 deg margin would then disable the arm on Q)."""
    pose = {}
    for joint in JOINTS:
        stop_check()
        angle = read_follower_joint(follower, joint)
        state = follower.motors[joint].get_state()
        if state is None or state.status_code:
            raise RuntimeError(f"{joint_label(joint)} 电机反馈缺失或报告故障。")
        lower, upper = follower.config.joint_limits[joint]
        # The jaws can end up past their closed limit (an empty fast close can leave J7 several degrees
        # below zero; aborting on that would disable the whole arm, which drops). A jaw reading never lets the
        # arm fall, so it must not abort a powered return; callers handle the gripper themselves.
        if joint != "gripper" and not lower - margin_deg <= angle <= upper + margin_deg:
            raise ReturnPoseOutOfRange(joint_label(joint), angle)
        pose[joint] = angle
    return pose


def jaw_out_of_range(follower, angle):
    lower, upper = follower.config.joint_limits["gripper"]
    return not lower - START_DRIFT_DEG <= angle <= upper + START_DRIFT_DEG


def stable_disabled_pose(follower, *, verify_motion_pose=None, stop_check=None):
    stop_options = {} if stop_check is None else {'stop_check': stop_check}
    anchor = read_return_pose(follower, **stop_options)
    if verify_motion_pose is not None:
        verify_motion_pose(anchor)
    still_since = perf_counter()
    deadline = still_since + RETURN_WAIT_STILL_S
    while True:
        sleep(PERIOD)
        actual = read_return_pose(follower, **stop_options)
        if verify_motion_pose is not None:
            verify_motion_pose(actual)
        now = perf_counter()
        if now >= deadline:
            raise StartPoseNotReady("从臂失能后还未停稳。")
        if any(abs(actual[joint] - anchor[joint]) > RETURN_STILL_DEG for joint in JOINTS):
            anchor, still_since = actual, now
        elif now - still_since >= RETURN_SETTLE_S:
            return actual


def return_waypoint(start, reference):
    """Stage 1 brings J1/J4/J5/J6 home and J2 to +45 deg
    while J3 and the gripper hold, which lifts the jaws off the table before the wrist turns."""
    waypoint = dict(start)
    for joint in ("shoulder_pan", "wrist_flex", "wrist_yaw", "wrist_roll"):
        waypoint[joint] = reference[joint]
    waypoint["shoulder_lift"] = TASK_RETURN_J2_DEG
    return waypoint


def drive_to_pose(follower, start_pose, reference, *, check_stop, stop_options,
                  verify_motion_pose=None, audit=None, untracked=(), progress=None):
    """Drive the enabled follower from start_pose to reference along the task's return
    path (two linear stages at 0.5 deg per 20 ms, see return_waypoint), then wait until it settles.

    Joints in `untracked` are commanded but not required to follow (a gripper closed on a part).
    progress["command"], if given, always holds the command the motors were last sent (for a pause on error).
    Near the start pose but not settled in time counts as arrived: the arm rests there once released."""
    tracked = [joint for joint in JOINTS if joint not in untracked]
    progress = {} if progress is None else progress
    stop_options = dict(stop_options)
    stop_options.setdefault("margin_deg", POWERED_RANGE_MARGIN_DEG)
    limits = follower.config.joint_limits
    direction = follower.config.joint_directions
    start = {joint: clamp(start_pose[joint], *limits[joint]) for joint in JOINTS}
    waypoint = {joint: clamp(value, *limits[joint]) for joint, value in return_waypoint(start, reference).items()}
    for stage_start, stage_end in ((start, waypoint), (waypoint, reference)):
        frames = max(1, math.ceil(max(abs(stage_end[j] - stage_start[j]) for j in JOINTS) / RETURN_STEP_DEG))
        for frame in range(1, frames + 1):
            tick = perf_counter()
            fraction = frame / frames
            target = {j: stage_start[j] + (stage_end[j] - stage_start[j]) * fraction for j in JOINTS}
            check_stop()
            if verify_motion_pose is not None:
                verify_motion_pose(target)
            follower.send_action({f"{joint}.pos": target[joint] / direction[joint] for joint in JOINTS})
            progress["command"] = target
            if audit is not None:
                audit['commands_accepted'] += 1
            # Cached feedback (the official path reads none); a joint that cannot follow stops the return.
            observation = follower.get_observation()
            for joint in tracked:
                limit = RETURN_TRACK_DEG[1] if joint == "gripper" else RETURN_TRACK_DEG[0]
                if abs(observation[f"{joint}.pos"] - target[joint]) > limit:
                    raise StartPoseNotReady(f"{joint_label(joint)} 未跟上回位目标（实测 "
                                            f"{observation[f'{joint}.pos']:+.1f}°，目标 {target[joint]:+.1f}°）。")
            sleep(max(0.0, RETURN_STEP_S - (perf_counter() - tick)))
    # Hold the end pose until fresh readings show it there and still.
    deadline = perf_counter() + RETURN_SETTLE_TIMEOUT_S
    settled = None
    while True:
        check_stop()
        follower.send_action({f"{joint}.pos": reference[joint] / direction[joint] for joint in JOINTS})
        progress["command"] = dict(reference)
        actual = read_return_pose(follower, **stop_options)
        if verify_motion_pose is not None:
            verify_motion_pose(actual)
        now = perf_counter()
        tracked_pose = {**reference, **{j: actual[j] for j in tracked}}
        arrived = outside_pose_tolerance(tracked_pose, reference) is None
        if arrived:
            if settled is None or any(abs(actual[j] - settled[1][j]) > RETURN_STILL_DEG for j in tracked):
                settled = (now, actual)
            elif now - settled[0] >= RETURN_SETTLE_S:
                return
        else:
            settled = None
        if now >= deadline:
            if outside_pose_tolerance(tracked_pose, reference, START_TOLERANCE_DEG, released=True) is None:
                print("从臂已回到起始位附近（没完全停稳或差一点点），在起始位放下。", flush=True)
                return
            worst = max(tracked, key=lambda j: abs(actual[j] - reference[j]))
            raise StartPoseNotReady(f"从臂未在回位时间内到达并停稳（差得最多的是 {joint_label(worst)}："
                                    f"实测 {actual[worst]:+.1f}°，目标 {reference[worst]:+.1f}°）。")
        sleep(PERIOD)


def smoothstep_unit(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3.0 - 2.0 * x)


def settle_on_hold(follower, held, arm):
    """Keep sending the held command until the arm joints are still for HOLD_SETTLE_S, at most
    HOLD_SETTLE_TIMEOUT_S, and return the last measured pose either way. A static offset from the command
    (gravity sag, a part in contact) is normal here; drive_to_pose checks the tracking at every step."""
    direction = follower.config.joint_directions
    hold = {f"{joint}.pos": held[joint] / direction[joint] for joint in JOINTS}
    deadline = perf_counter() + HOLD_SETTLE_TIMEOUT_S
    previous, still_since = None, None
    while True:
        actual = read_return_pose(follower, margin_deg=POWERED_RANGE_MARGIN_DEG)
        now = perf_counter()
        if previous is not None and all(abs(actual[joint] - previous[joint]) <= RETURN_STILL_DEG for joint in arm):
            still_since = now if still_since is None else still_since
            if now - still_since >= HOLD_SETTLE_S:
                return actual
        else:
            still_since = None
        if now >= deadline:
            return actual
        return_stop_check()
        follower.send_action(hold)
        previous = actual
        sleep(PERIOD)


def slide_command(follower, command, goal, joints, progress=None):
    """Move the held command of `joints` onto `goal` (motor degrees) in REANCHOR_S; returns the new command."""
    direction = follower.config.joint_directions
    start, command, began = dict(command), dict(command), perf_counter()
    while True:
        fraction = smoothstep_unit((perf_counter() - began) / REANCHOR_S)
        for joint in joints:
            command[joint] = start[joint] + (goal[joint] - start[joint]) * fraction
        follower.send_action({f"{joint}.pos": command[joint] / direction[joint] for joint in JOINTS})
        if progress is not None:
            progress["command"] = dict(command)
        if fraction >= 1.0:
            return command
        return_stop_check()
        sleep(PERIOD)


def alert_sound():
    """The operator watches the arm, not the window. Returns at once; silent where there is no sound device."""
    try:
        import winsound
        winsound.PlaySound("SystemHand", winsound.SND_ALIAS | winsound.SND_ASYNC)
    except (ImportError, RuntimeError):
        pass


def hold_until_user(power, command, reason):
    """Non-emergency trouble: keep the follower powered on `command` (motor degrees), sound once, and wait until the
    operator decides. Enter returns (go on from here); Esc raises KeyboardInterrupt and the caller releases the arm."""
    follower = power.follower
    direction = follower.config.joint_directions
    action = {f"{joint}.pos": command[joint] / direction[joint] for joint in JOINTS}
    print(f"回位暂停：{reason}\n从臂保持上力停在原地，不会失能，也不会自己动。清开挡住的东西，人和手退到回位路线外，"
          "再按 Enter 从这里带力回起始位；Esc 失能（从臂会落下，请先扶住）。", flush=True)
    alert_sound()
    KEYS.take()   # a Q or Enter typed before this message does not count
    warned = False
    while True:
        for key in KEYS.take():
            if key == ESCAPE:
                raise KeyboardInterrupt
            if key in ("\r", "\n"):
                return
        try:
            follower.send_action(action)
        except Exception as exc:
            if not warned:
                print(f"保持指令发不出去（{exc}）。CAN 可能断了：请扶住从臂，再按急停或断电。", flush=True)
                warned = True
        sleep(PERIOD)


def pause_under_torque(power, command, reason):
    """After a failure with the arm powered: take the push off any joint held far from its command (a part, a
    hand), keep it there powered and wait for the operator. Returns the held command to retry from."""
    follower = power.follower
    try:
        measured = read_return_pose(follower, margin_deg=POWERED_RANGE_MARGIN_DEG)
    except KeyboardInterrupt:
        raise
    except Exception:
        measured = None   # no fresh reading: hold the last command as it is
    if measured is not None:
        blocked = [joint for joint in JOINTS if joint != "gripper"
                   and abs(measured[joint] - command[joint]) > BLOCKED_DEG]
        if blocked:
            goal = {joint: clamp(measured[joint], *follower.config.joint_limits[joint]) for joint in blocked}
            progress = {"command": dict(command)}
            try:
                command = slide_command(follower, command, goal, blocked, progress)
            except KeyboardInterrupt:
                raise
            except Exception:
                command = progress["command"]   # hold whatever the motors were last told
    hold_until_user(power, command, reason)
    return dict(command)


def _return_attempt(follower, command, reference, progress):
    """One powered return from `command`, the motor degrees the motors hold. Returns the pose it started from."""
    arm = [joint for joint in JOINTS if joint != "gripper"]
    # Let the arm come to rest on the command it holds. Only the arm joints: the jaws may still be closing or
    # squeezing a part, and their start is handled below.
    actual = settle_on_hold(follower, command, arm)
    worst = max(arm, key=lambda joint: abs(actual[joint] - command[joint]))
    if abs(actual[worst] - command[worst]) > RETURN_TRACK_DEG[0]:
        # Blocked far from its command (pressed into something, held by a hand): the return would stop at its
        # first step. Slide the command onto the measured pose, which also takes the push off the part.
        print(f"从臂离最后的指令差 {actual[worst] - command[worst]:+.1f}°（{joint_label(worst)}，可能被挡住），"
              "先把指令移到实际位置松开顶力，再带力回位。", flush=True)
        goal = {joint: clamp(actual[joint], *follower.config.joint_limits[joint]) for joint in arm}
        command = slide_command(follower, command, goal, arm, progress)
        actual = settle_on_hold(follower, command, arm)
    # Start from the command the motors already hold, so the first step has no jump.
    options = {"check_stop": return_stop_check, "stop_options": {}, "progress": progress}
    if jaw_out_of_range(follower, actual["gripper"]):
        # Jaws closed past their limit (empty fast close, fingers possibly wedged): bring the arm back
        # under torque anyway and only command the jaws towards the start value, without requiring them.
        print(f"夹爪读数 {actual['gripper']:+.1f}° 超出行程（空夹合过头，手指可能卡住）：照常带力回位，"
              "途中不检查夹爪；回到起始位后请看一眼夹爪手指。", flush=True)
        drive_to_pose(follower, command, reference, untracked=("gripper",), **options)
    elif abs(actual["gripper"] - command["gripper"]) > GRIP_BLOCKED_DEG:
        # A part is still in the gripper: keep squeezing it on the way back instead of dropping it mid-air.
        print("夹爪没合到位（可能还夹着零件）：回位途中继续夹紧，到起始位失能后会松开，请留意零件掉落。", flush=True)
        drive_to_pose(follower, command, dict(reference, gripper=command["gripper"]), untracked=("gripper",),
                      **options)
    else:
        drive_to_pose(follower, command, reference, **options)
    return actual


def log_return_problem(power, problem, trace, count, command):
    """fault.json next to the take for each problem on the way back (pose-check ones used to leave none)."""
    if not hasattr(problem, "recording_context"):
        problem.recording_context = {"stage": "return_to_start", "frame_index": None, "detected_unix_ns": time_ns()}
    problem.recording_context["held_command_deg"] = dict(command)
    directory = trace.with_name(trace.stem + "-return-fault" + (f"-{count}" if count > 1 else ""))
    try:
        report = describe_fault(power, problem, "return_to_start", int(trace.stem.rsplit("-", 1)[1]))
        report["artifacts"] = {"saved_telemetry": f"../{trace.name}"}
        write_fault_log(directory, report)
        print(f"已保存回位问题日志。\n{directory / 'fault.json'}", flush=True)
    except Exception as archive_error:
        print(f"写入回位问题日志失败：{archive_error}", file=sys.stderr, flush=True)


def return_under_torque(power, last_sent, reference, trace, *, wait_first=None):
    """After Q (or an error during a take): keep the follower powered, let it settle on its last command, drive
    it slowly back to the batch start pose and release it only there. A problem on the way stops it where it
    is, still powered, until Enter retries or Esc releases it (see POWERED_RANGE_MARGIN_DEG). wait_first: why the
    arm must stand still until the operator presses Enter before this return starts (an error nobody expected:
    a hand may be on the arm or a part in a hole). Called before saving, so the recorded take is never lost.
    Returns None, or the KeyboardInterrupt after Esc (or a motor's overheat protection) released the arm."""
    going = ("从臂保持上力回起始位（先 J2 到 45°、手腕回正，再收回），到位后才失能。"
             "请留在活动范围外，Esc 立即失能。")
    if wait_first is None:
        print(f"已停止采集。{going}", flush=True)
    command = dict(last_sent)
    problems = 0
    failure = None
    try:
        if wait_first is not None:
            command = pause_under_torque(power, command, wait_first)
            print(going, flush=True)
        while True:
            progress = {"command": dict(command)}
            try:
                _return_attempt(power.follower, command, reference, progress)
                break
            except Exception as problem:   # never a reason to release the arm; Esc is a KeyboardInterrupt
                problems += 1
                log_return_problem(power, problem, trace, problems, progress["command"])
                command = pause_under_torque(power, progress["command"], str(problem))
                print("正在回起始位：从停住的位置重新带力回位。Esc 可取消。", flush=True)
    except KeyboardInterrupt as exc:
        failure = exc
    finally:
        power.disable()
    if failure is None:
        print("从臂已带力回到起始位，已失能。", flush=True)
        return None
    if str(failure) == "Overheat detected":
        print("电机过热保护触发，从臂已失能。录到的内容照常保存。", flush=True)
    else:
        print("已按 Esc 取消回位，从臂已失能。录到的内容照常保存。", flush=True)
    return failure


def keep_for_return(exc, hold_command, start_pose):
    """In a take's error handler: an error that is not an emergency leaves the follower powered on its last
    command and tells record_session where to bring it back from. KeyboardInterrupt (Ctrl+C, a motor's
    overheat protection) and errors before the first command release it as before. Returns keep_powered."""
    if not isinstance(exc, Exception) or hold_command is None:
        return False
    exc.hold_command, exc.start_pose = dict(hold_command), dict(start_pose)
    return True


def return_after_error(power, exc, reference, trace):
    """record_session: a take stopped on an error with the arm still powered -> it stands still and sounds once;
    after Enter it goes home under torque (pausing on any trouble, see return_under_torque), then the error is
    handled as before. It never sets off home by itself: the operator's hand may be on it."""
    hold = getattr(exc, "hold_command", None)
    if hold is None or not power.needs_disable:
        return
    try:
        return_under_torque(power, hold, reference if reference is not None else exc.start_pose, trace,
                            wait_first=f"采集中出错：{exc}")
    except Exception as return_error:
        print(f"出错后的带力回位没有完成：{return_error}", file=sys.stderr, flush=True)


def return_to_start(power, reference, *, verify_motion_pose=None, verify_start_pose=None,
                    stop_check=None, max_enable_change_deg=None, audit=None):
    """Return after saving, with no dataset, camera or leader input."""
    follower = power.follower
    for joint in JOINTS:
        lower, upper = follower.config.joint_limits[joint]
        if not lower <= reference[joint] <= upper:
            raise RuntimeError(f"{joint_label(joint)} 的起始位超出原有行程。")
    if verify_motion_pose is not None:
        verify_motion_pose(reference)
    check_stop = return_stop_check if stop_check is None else stop_check
    stop_options = {} if stop_check is None else {'stop_check': stop_check}
    start_options = dict(stop_options)
    if verify_start_pose is not None or verify_motion_pose is not None:
        start_options['verify_motion_pose'] = verify_start_pose or verify_motion_pose
    # Saving occurs with torque off, so the last recorded pose can be stale.
    measured = stable_disabled_pose(follower, **start_options)
    if outside_pose_tolerance(measured, reference, released=True) is None:
        check_stop()
        return
    if (jaw_out_of_range(follower, measured["gripper"])
            and outside_pose_tolerance(dict(measured, gripper=reference["gripper"]), reference, released=True) is None):
        # The arm is home; only the jaws sit past their limit. Powering the arm cannot fix wedged fingers.
        raise StartPoseNotReady(f"从臂已在起始位，但夹爪读数 {measured['gripper']:+.1f}° 合过了头（手指可能卡在一起）。"
                                "请用手把从臂夹爪掰回刚好合拢的位置。")

    print("正在回起始位（先 J2 到 45°、手腕回正，再收回）。请留在活动范围外，Esc 可取消。", flush=True)
    try:
        if audit is not None:
            audit.update(enable_requested_monotonic_s=perf_counter(), commands_accepted=0)
        power.enable(returning=True, **stop_options)
        if audit is not None:
            audit['enable_completed'] = True
        enabled_pose = read_return_pose(follower, **stop_options)
        if verify_motion_pose is not None:
            verify_motion_pose(enabled_pose)
        tolerance = max_enable_change_deg
        if tolerance is None:
            tolerance = RETURN_TOLERANCE_DEG
        elif not isinstance(tolerance, tuple):
            tolerance = (tolerance, tolerance)
        if joint := outside_pose_tolerance(enabled_pose, measured, tolerance):
            # Nothing commanded yet and the arm was resting unpowered a moment ago: releasing it again is safe.
            raise StartPoseNotReady(f"从臂 {joint_label(joint)} 使能时移位，已停止回位。")
        # Once it moves, trouble on the way stops it where it is, powered, until Enter or Esc.
        progress, start_pose = {}, enabled_pose
        while True:
            try:
                drive_to_pose(follower, start_pose, reference, check_stop=check_stop, stop_options=stop_options,
                              verify_motion_pose=verify_motion_pose, audit=audit, progress=progress)
                break
            except Exception as problem:
                if "command" not in progress:
                    raise
                start_pose = pause_under_torque(power, progress["command"], str(problem))
                print("正在回起始位：从停住的位置重新带力回位。Esc 可取消。", flush=True)
    except (Exception, KeyboardInterrupt) as exc:
        if audit is not None:
            audit.update(error=str(exc) or type(exc).__name__, failure_monotonic_s=perf_counter(),
                         plugin_overheat=isinstance(exc, KeyboardInterrupt) and str(exc) == 'Overheat detected')
        if isinstance(exc, Exception) and not hasattr(exc, "recording_context"):
            exc.recording_context = {"stage": "return_to_start", "frame_index": None, "detected_unix_ns": time_ns()}
        raise
    finally:
        try:
            power.disable()
        finally:
            if audit is not None:
                audit['disable'] = power.last_disable

    final_options = dict(stop_options)
    if verify_motion_pose is not None:
        final_options['verify_motion_pose'] = verify_motion_pose
    final = stable_disabled_pose(follower, **final_options)
    check_start_pose(final, reference)
    check_stop()


def return_for_next_take(power, reference, saved_trace):
    try:
        return_to_start(power, reference)
    except StartPoseNotReady as exc:
        return str(exc)
    except KeyboardInterrupt:
        print("已取消回位，已经保存的条目保留。", flush=True)
        raise
    except Exception as exc:
        # Before the first saved take there is no trace to put the log next to; never let the
        # logging step hide the real error.
        if saved_trace is not None:
            try:
                directory = saved_trace.with_name(saved_trace.stem + "-return-fault")
                episode_index = int(saved_trace.stem.rsplit("-", 1)[1])
                report = describe_fault(power, exc, "return_to_start", episode_index)
                report["artifacts"] = {"saved_telemetry": f"../{saved_trace.name}"}
                write_fault_log(directory, report)
                print(f"已保存回位故障日志。\n{directory / 'fault.json'}", flush=True)
            except Exception as archive_error:
                print(f"写入故障日志失败：{archive_error}", file=sys.stderr, flush=True)
        if isinstance(exc, ReturnPoseOutOfRange) and not power.needs_disable:
            return f"{exc} 请确认从臂有稳固支撑，恢复到原有行程内并放稳。"
        kept = "已保存的条目保留，" if saved_trace is not None else ""
        raise RuntimeError(f"{kept}回位未完成：{exc}") from exc
    print("从臂已在本批起始位附近停稳并失能。可以复位物体、准备下一条。", flush=True)
    return None


def follow(leader, power, cameras, writer, reference):
    import numpy as np

    follower = power.follower
    overhead = cameras["overhead"]
    black_overhead = np.zeros((overhead.height, overhead.width, 3), dtype=np.uint8)
    limits = follower.config.joint_limits
    initial = read_follower(follower)
    checked_start_origin(initial, limits)
    check_start_pose(initial, reference)
    leader_now = read_leader(leader)
    check_grippers_closed(initial, leader_now)
    closed_ring = leader_now["gripper"].filtered_deg
    print("已待命，从臂失能。白色指环向外打开，停约一秒，再合回。", flush=True)
    if not wait_for_ring(leader, closed_ring):
        return Take()

    current = read_follower(follower)
    origin = checked_start_origin(current, limits)
    if any(abs(current[joint] - initial[joint]) > START_DRIFT_DEG for joint in JOINTS):
        raise StartPoseNotReady("待命时从臂姿态变了。")
    check_start_pose(current, reference)
    camera_frames(cameras, overhead_placeholder=black_overhead)
    previous = {joint: sample.filtered_deg for joint, sample in read_leader(leader).items()}
    if read_stop_key():
        return Take()

    direction = follower.config.joint_directions
    displacement = dict.fromkeys(JOINTS, 0.0)
    frame_index = 0
    overhead_missing = False
    missing_frames = 0
    writer.check()
    stage = "enable_follower"
    last_sent = None
    keep_powered = False
    try:
        power.enable()
        epoch = perf_counter()
        print("正在采集。结束时先松开零件、把夹爪抬离桌面，再按 Q：从臂带力慢速回起始位后才失能，然后保存。", flush=True)
        print("Esc 立即失能且不回位（从臂会落下）。异常时直接急停或断电。", flush=True)
        while True:
            if stop_key := read_stop_key():
                break
            start, wall_time = perf_counter(), time_ns()
            stage = "read_leader"
            samples = read_leader(leader)
            leader_time = perf_counter()
            polled_joint, poll_ms = None, None
            stage = "read_follower"
            if frame_index % 2 == 0:
                # The adapter can return cached positions. Check fresh CAN replies in turn.
                polled_joint = JOINTS[(frame_index // 2) % len(JOINTS)]
                poll_start = perf_counter()
                read_follower_joint(follower, polled_joint)
                poll_ms = (perf_counter() - poll_start) * 1000
            observation = follower.get_observation()
            follower_time = perf_counter()
            stage = "read_cameras"
            images, image_times = camera_frames(cameras, overhead_placeholder=black_overhead)
            angles = {joint: sample.filtered_deg for joint, sample in samples.items()}
            action = {}
            feedback = {}
            stage = "check_follower_feedback"
            for joint in JOINTS:
                fields = (observation[f"{joint}.{suffix}"] for suffix in ("pos", "vel", "torque"))
                state = follower.motors[joint].get_state()
                if state is None or not all(map(math.isfinite, fields)):
                    raise RuntimeError(f"从臂 {joint_label(joint)} 未读到有效反馈")
                feedback[joint] = state
                displacement[joint] += math.remainder(angles[joint] - previous[joint], 360.0)
                action[f"{joint}.pos"] = origin[joint] / direction[joint] + displacement[joint]
            if stop_key := read_stop_key():
                break
            stage = "recording_queue"
            writer.check()
            stage = "send_action"
            sent = follower.send_action(action)
            send_time = perf_counter()
            last_sent = {joint: sent[f"{joint}.pos"] for joint in JOINTS}
            # Convert the applied target back to action coordinates so replay maps it only once.
            applied_action = {f"{joint}.pos": sent[f"{joint}.pos"] / direction[joint] for joint in JOINTS}
            overhead_time = image_times["overhead"]
            missing = overhead_time is None
            if missing != overhead_missing:
                if missing:
                    print("俯视相机断流，正在用黑帧占位。主从跟随和录制继续。", flush=True)
                else:
                    print("俯视相机恢复，已接回实际画面。", flush=True)
                overhead_missing = missing
            missing_frames += int(missing)
            telemetry_row = [
                frame_index, wall_time, start - epoch, leader_time - epoch, follower_time - epoch,
                send_time - epoch, image_times["wrist"] - epoch,
                None if missing else overhead_time - epoch, int(not missing),
                *(samples[joint].raw_deg for joint in JOINTS),
                *(angles[joint] for joint in JOINTS),
                *(int(samples[joint].reliable) for joint in JOINTS),
                *(action[f"{joint}.pos"] * direction[joint] for joint in JOINTS),
                *(sent[f"{joint}.pos"] for joint in JOINTS),
                *(observation[f"{joint}.{suffix}"] for suffix in ("pos", "vel", "torque") for joint in JOINTS),
                joint_label(polled_joint) if polled_joint is not None else None, poll_ms,
                *(getattr(feedback[joint], field) for field in ("status_code", "arbitration_id", "t_mos")
                  for joint in JOINTS),
            ]
            stage = "recording_queue"
            writer.submit(observation | images, applied_action, telemetry_row)
            previous = angles
            frame_index += 1
            sleep(max(0.0, PERIOD - (perf_counter() - start)))
        # A clean Q keeps torque on; the caller returns the follower before releasing it.
        keep_powered = stop_key == "q" and last_sent is not None
    except BaseException as exc:
        exc.recording_context = {"stage": stage, "frame_index": frame_index, "detected_unix_ns": time_ns()}
        keep_powered = keep_for_return(exc, last_sent, origin)
        raise
    finally:
        if not keep_powered:
            try:
                power.disable()
            except BaseException as exc:
                exc.recording_context = {"stage": "disable_follower", "frame_index": frame_index,
                                         "detected_unix_ns": time_ns()}
                raise
    return Take(frame_index, missing_frames, origin, stop_key, last_sent if keep_powered else None)


READY_PROMPT = "放稳两臂并合回白色指环。按 Enter 准备一条，输入 Q 后回车结束。"


def check_brightness(power, cameras, reference):
    """Before a take, with the arm resting at the start pose, keep both pictures as bright as the
    reference recordings (b601_camera_brightness.py). Never stops the take."""
    from b601_camera_brightness import ensure
    roles = ("overhead", "wrist")
    try:
        pose = read_follower(power.follower)
        if reference is not None and outside_pose_tolerance(pose, reference, START_TOLERANCE_DEG, released=True):
            roles = ("overhead",)  # the wrist camera sees another view; the start check stops the take anyway
        return ensure(cameras, roles)
    except Exception as exc:
        print(f"相机亮度检查没有完成（{exc}），本条照常录制。", flush=True)
        return {}


def timing_warning(trace, period=PERIOD):
    """A warning line when the saved take's frames came late (the dataset assumes a fixed 25 Hz)."""
    try:
        with trace.open(encoding="utf-8", newline="") as file:
            stamps = [float(row["cycle_s"]) for row in csv.DictReader(file)]
    except (OSError, KeyError, ValueError):
        return None
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    late = sum(gap > period * 1.25 for gap in gaps)
    if not gaps or late <= 0.01 * len(gaps):
        return None
    return (f"注意：本条有 {late} 帧（{100 * late / len(gaps):.1f}%）间隔超过 {period * 1250:.0f} ms，"
            f"最长 {max(gaps) * 1000:.0f} ms，轨迹时间不均匀。请关掉占资源的程序后再录。")


def record_brightness(root, episode_index, brightness, cameras):
    """One line per saved episode: the camera controls and how bright the picture was before the take."""
    import json
    line = {"episode_index": episode_index, "time": datetime.now().isoformat(timespec="seconds"), "cameras": {}}
    for role, camera in cameras.items():
        line["cameras"][role] = {"controls": dict(getattr(camera, "locked_controls", None) or {}),
                                 "picture_ratio": round(brightness[role]["ratio"], 3) if role in brightness else None,
                                 "recalibrated": brightness.get(role, {}).get("recalibrated")}
    try:
        with (root / "camera-brightness.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"相机参数记录没写进去：{exc}", file=sys.stderr, flush=True)


def record_session(leader, power, cameras, task, *, take_fn=None, header=TELEMETRY_COLUMNS, ready_prompt=READY_PROMPT,
                   after_save=None, never_power=False):
    """One batch of takes. take_fn(leader, power, cameras, writer, reference) records one take
    (default: leader-follower teleoperation); b601_teach.py passes hand guiding instead, b601_rollout.py the
    policy. after_save(root, episode_index, take), if given, runs once a take is saved (b601_rollout.py asks for
    the outcome label there). never_power is the dry run: no powered return, a person lays the arm back."""
    take_fn = take_fn or follow
    follower = power.follower
    run_name = datetime.now().strftime("capture-%Y%m%d-%H%M%S-%f")
    root = TASK.recordings_dir / run_name
    reference = load_start_pose()
    if reference is not None:
        # The saved pose is a measured rest pose and may sit a hair outside a limit (J3 just below
        # its 0 deg limit); use it clamped, as the first-take origin always was.
        reference = checked_start_origin(reference, follower.config.joint_limits)
        print(f"本批用保存的起始位（{START_POSE_FILE.name}）。从臂不在起始位时，"
              + ("空跑不上力，要用手扶回去。" if never_power else "提示后按 Enter 会带力慢速回去。"), flush=True)
    pose_issue = None
    retry_return = False
    last_saved_trace = None
    while True:
        if pose_issue is None:
            if reference is None:
                print("摆好能稳住的从臂起始位。第一条开录时会记住它，本批每条按 Q 保存后都回到这里。", flush=True)
            print(ready_prompt, flush=True)
        else:
            next_action = ("清空回程范围后按 Enter 重试自动回位"
                           if retry_return else "放稳两臂后按 Enter 复查起始姿态")
            print(f"{pose_issue} 从臂保持失能。{next_action}，输入 Q 后回车结束。", flush=True)
        with KEYS.paused():
            entered = input().strip()
        if entered:
            return
        if retry_return:
            pose_issue = return_for_next_take(power, reference, last_saved_trace)
            retry_return = pose_issue is not None
            continue
        pose_issue = None
        brightness = check_brightness(power, cameras, reference)
        dataset = open_dataset(root, follower, cameras, FPS)
        episode_index = dataset.num_episodes
        trace = root / f"telemetry-episode-{episode_index:06d}.csv"
        partial = trace.with_suffix(".partial.csv")
        stage = "prepare_or_record"
        return_failure = None
        try:
            with partial.open("w", encoding="utf-8", newline="") as file:
                with EpisodeWriter(dataset, task, csv.writer(file), header, flush=file.flush) as writer:
                    take = take_fn(leader, power, cameras, writer, reference)
                    if take.last_sent is not None:
                        # Still powered after Q: return first, so the arm never drops while saving.
                        target = take.start_pose if reference is None else reference
                        return_failure = return_under_torque(power, take.last_sent, target, trace)
            if take.frames:
                stage = "save_episode"
                if take.stop_key == "q":
                    print("正在保存本条。", flush=True)
                else:
                    print("已停止采集，从臂已失能。正在保存已录内容。", flush=True)
                dataset.save_episode()
                record_brightness(root, episode_index, brightness, cameras)
        except StartPoseNotReady as exc:
            return_after_error(power, exc, reference, trace)
            partial.unlink(missing_ok=True)
            pose_issue = str(exc)
            range_blocked = isinstance(exc, StartPoseOutOfRange)
            retry_return = not never_power and reference is not None and not range_blocked and not isinstance(exc, TakeNotStarted)
            if range_blocked:
                directory = trace.with_name(trace.stem + "-start-check")
                try:
                    report = describe_fault(power, exc, "check_start_pose", episode_index)
                    write_fault_log(directory, report)
                    print(f"已保存起始姿态检查日志。\n{directory / 'fault.json'}", flush=True)
                except Exception as archive_error:
                    print(f"写入起始姿态检查日志失败，{archive_error}", file=sys.stderr, flush=True)
            continue
        except BaseException as exc:
            return_after_error(power, exc, reference, trace)
            try:
                report = describe_fault(power, exc, stage, episode_index)
                if stage == "save_episode":
                    directory = trace.with_name(trace.stem + "-interrupted")
                    report["artifacts"] = {"partial_telemetry": f"../{partial.name}"}
                    write_fault_log(directory, report)
                else:
                    directory = preserve_interrupted_episode(dataset, partial, report, keep_video=not power.needs_disable)
                print(f"已保存故障日志和可保留的诊断文件。\n{directory}", flush=True)
            except Exception as archive_error:
                print(f"写入故障日志失败：{archive_error}", file=sys.stderr, flush=True)
            finally:
                if stage != "save_episode":
                    dataset.clear_episode_buffer(delete_images=False)
            raise
        finally:
            dataset.finalize()
        if not take.frames:
            partial.unlink(missing_ok=True)
            return
        partial.replace(trace)
        last_saved_trace = trace
        print(f"第 {episode_index + 1} 条已保存，共 {take.frames} 帧。\n{root}", flush=True)
        if warning := timing_warning(trace):
            print(warning, flush=True)
        if after_save is not None:
            after_save(root, episode_index, take)
        if take.missing_frames:
            print(f"俯视缺失 {take.missing_frames} 帧，已用黑帧占位并在 CSV 中标记。", flush=True)
        if take.stop_key != "q":
            return
        if reference is None:
            reference = take.start_pose
        if never_power:
            continue    # the next take checks the start pose and asks a person to lay the arm there
        if return_failure is None:
            # Normally already back: this only confirms the released arm rests at the start pose.
            pose_issue = return_for_next_take(power, reference, trace)
        elif isinstance(return_failure, StartPoseNotReady):
            pose_issue = str(return_failure)
        elif isinstance(return_failure, ReturnPoseOutOfRange):
            pose_issue = f"{return_failure} 请确认从臂有稳固支撑，恢复到原有行程内并放稳。"
        elif isinstance(return_failure, KeyboardInterrupt) and str(return_failure) != "Overheat detected":
            pose_issue = "回位已取消。"
        else:
            raise RuntimeError(f"已保存的条目保留，回位未完成：{return_failure}") from return_failure
        retry_return = pose_issue is not None


def ask_task():
    """The task text is the instruction the model gets: every episode of the project must use the same string."""
    with KEYS.paused():
        entered = input(f"任务描述：直接回车使用标准描述「{DEFAULT_TASK}」；测试请输入别的文字；输入 q 退出\n").strip()
    if entered.lower() == "q":
        return None
    task = entered or DEFAULT_TASK
    if normalise_task(task) == normalise_task(DEFAULT_TASK):
        task = DEFAULT_TASK
    if task != DEFAULT_TASK:
        print(f"注意：本批任务描述是「{task}」，不是标准描述，不能混进正式训练数据。", flush=True)
    return task


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="read both arms and both cameras; the follower gets no enable and no disable")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    try:
        if not args.check:
            if not sys.stdin.isatty():
                raise RuntimeError("请在本机终端运行或双击 rebot-follow.cmd，以便随时按 Esc 停止。")
            watch_web_parent("follow")   # started from the 现场采集 page: wind down safely if the page goes away
            print("B601-RS + reBot Arm 102  |  LeRobot 双相机采集")
            print(f"任务：{TASK.title}（{TASK.name}）  录像目录：{TASK.recordings_dir}")
            print("请关闭其他机械臂控制程序，清空从臂活动范围，并确认能立即急停或断电。")
            task = ask_task()
            if task is None:
                return 0
        with ((connect_for_check() if args.check else connect_disabled()) as (leader, power),
              connect_cameras(optional_overhead=not args.check) as cameras):
            if args.check:
                lead, follow_pos = read_leader(leader) if leader else None, read_follower(power.follower)
                for index, joint in enumerate(JOINTS, 1):
                    print(f"J{index}  " + (f"主臂 {lead[joint].filtered_deg:+.2f}°  " if lead else "") + f"从臂 {follow_pos[joint]:+.2f}°")
                images, _ = camera_frames(cameras)
                for name, image in images.items():
                    print(f"{name} 相机 {image.shape[1]}×{image.shape[0]}")
                print(f"{'两臂' if lead else '从臂'}七轴和两路相机通过检查。全程只读，没有给从臂上力或断力。")
                if reason := not_resting(follow_pos):
                    print(f"注意：{reason}。它要是还带着力悬着，先扶住再断电或开采集程序。")
            else:
                record_session(leader, power, cameras, task)
        return 0
    except (KeyboardInterrupt, EOFError):
        return 0
    except Exception as exc:
        print(f"采集已退出：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
