"""拖动示教采集（B601-RS）：从臂用 Seeed 官方重力补偿"失重"，人手直接拖动；夹爪手动张开，按 A 由电机限力合拢。

Uses only the plugin's official send_action path with gravity_compensation=True:
    torque = kp * (target - q) + kd * (0 - dq) + gravity(q)   (official URDF model)
During a take the six arm joints run with kp = 0 and a light damping, so the hand moves the arm and
the gravity feed-forward carries its weight (the model is within ~0.4 N·m of the measured holding
torque on J2/J3). Past a software joint limit a soft
spring pushes back. Q blends back to the official stiff gains on the spot, then the same
return-under-torque / save / start-pose logic as rebot_follow.py runs.

The dataset has the same features and conventions as leader-follower takes: observation.state is
the measured motor angle, action is the target divided by the joint direction. The target is the
pose the hand reached one frame later; the gripper is labelled open or closed (see
GRIPPER_OPEN_ABOVE_DEG). The raw jaw angle stays in the telemetry CSV.

Hold the forearm or elbow, and keep the hand on the jaws out of the wrist camera where possible.
"""

import logging
import math
import sys
from time import perf_counter, sleep, time_ns

import numpy as np

import rebot_follow as rf
from b601_parent_watch import watch_web_parent
from b601_gripper import GRIP_TORQUE_NM, GripMotor
from rebot_capture import camera_frames, connect_cameras

JOINTS = rf.JOINTS
ARM = JOINTS[:-1]
FPS, PERIOD = rf.FPS, rf.PERIOD
ESCAPE = rf.ESCAPE

# Damping while hand guiding (N·m per rad/s). The official gravity gains use 3-5; lower values make
# the arm lighter to move. Raise them if the arm feels twitchy or drifts after letting go.
TEACH_KD = {"shoulder_pan": 0.4, "shoulder_lift": 0.6, "elbow_flex": 0.6,
            "wrist_flex": 0.3, "wrist_yaw": 0.2, "wrist_roll": 0.2}
# Share of the official gravity torque applied (1.0 = full model, which feels too strong);
# lower it if the arm rises on its own, raise it if it sinks when let go.
GRAVITY_SCALE = 0.85
LIMIT_SPRING_KP = 20.0      # N·m/rad beyond a software joint limit, pushing back to the limit
ENTER_HOLD_S, ENTER_BLEND_S = 0.3, 0.8   # stiff hold, then fade kp to zero
LEAVE_BLEND_S = 0.4         # after Q: fade back to the official stiff gains on the spot
# The operator opens and closes the jaws by hand. The plugin's gripper loop runs with kp = 0 and the
# drive damping it hard-codes (1.5) is lowered for the take: through the gearing, a hand moves the
# motor fast, so damping, not friction, made the jaws feel stiff (0.3 was still too much).
TEACH_GRIPPER_DRIVE_KD = 0.02
# No friction assist: even a 0.2 N·m assist (below the 0.25 N·m break-away measured at 5-51 deg) runs
# the jaws open on their own, friction being lower when wide open.
# Free jaws are kept inside this range by the plugin's own gripper spring (opened to 84 deg in use).
GRIPPER_FREE_RANGE_DEG = (0.0, 150.0)
# Gripper action label, two states: "closed" (0) and "open" (100). A policy commanding "closed" gets
# the same constant squeeze as the demonstration (b601_gripper.GRIP_TORQUE_NM), whatever the part.
# While the motor closes (A) or opens (space) the label is that command; with hand-moved jaws it
# follows the angle (open at or above GRIPPER_OPEN_ABOVE_DEG; opened fully they were at 88-127 deg).
# Protocol: open by hand before grasping, A on the part, space after placing it, before lifting away.
# The raw jaw angle stays in the telemetry CSV.
# The three values come from the task (task.yaml gripper.teach_label).
_LABEL = rf.TASK.gripper.teach_label
GRIPPER_OPEN_ABOVE_DEG = float(_LABEL.open_above_deg)
GRIPPER_OPEN_LABEL_DEG = float(_LABEL.open_deg)
GRIPPER_CLOSED_DEG = float(_LABEL.closed_deg)
# A: the motor closes the jaws and keeps squeezing at GRIP_TORQUE_NM, so the hand need not pinch them
# while carrying. (They do not close by themselves once the hand holds them still: that would also
# fire with the jaws paused short of the part.) Space opens them under power; pulling them
# open by hand also releases.
SETTLED_FRAMES = 5            # A: jaws still this many frames -> report the grip angle
SETTLED_STEP_DEG = 1.0        # "still": the jaw moved less than this between frames
RELEASE_PULL_DEG = 6.0        # held jaws pulled open by this much: back to hand control
AUTO_OPEN_DONE_DEG = 95.0     # space: powered opening ends here (or after the timeout)
AUTO_OPEN_TIMEOUT_S = 2.0

# The task supplies only its own clauses (task.yaml capture.prompts). The rest, including the
# "输入 Q 后回车结束" and "拖动模式：" markers that b601_web_console reads, stays fixed here.
_PROMPTS = rf.TASK.capture.prompts
READY_PROMPT = (f"{_PROMPTS.prepare}，按 Enter 开始一条（从臂上力后约 1 秒变轻，即可拖动）；"
                "输入 Q 后回车结束。")
TEACH_START_PROMPT = (f"拖动模式：握住小臂或肘部拖动从臂。{_PROMPTS.teach_grip}，"
                      "按 Q 保存并带力回位。Esc 立即失能（从臂会落下，请先扶住）。")
TEACH_COLUMNS = (
    "frame_index", "unix_time_ns", "cycle_s", "follower_read_s", "send_done_s",
    "wrist_frame_s", "overhead_frame_s", "overhead_valid",
    *(f"J{i}_{field}" for field in (
        "follower_deg", "follower_deg_s", "follower_torque_nm", "kp",
        "cached_status_code", "cached_mos_temp_c",
    ) for i in range(1, len(JOINTS) + 1)),
    "gripper_label_deg", "position_poll_joint", "position_poll_ms",
    # Recorded action in motor degrees (next measured pose; gripper as labelled), as rebot_follow names it.
    *(f"J{i}_sent_motor_deg" for i in range(1, len(JOINTS) + 1)),
)


def smoothstep(ratio):
    ratio = min(1.0, max(0.0, ratio))
    return ratio * ratio * (3.0 - 2.0 * ratio)


def read_keys():
    # Background reader, so a slow console cannot stall the 25 Hz loop (b601_keys.py).
    return rf.KEYS.take()


def set_gains(follower, kp, kd):
    """send_action reads these dicts on every call when gravity compensation is on."""
    follower.config.gravity_mit_kp = dict(kp)
    follower.config.gravity_mit_kd = dict(kd)


def gripper_label(measured_deg):
    return GRIPPER_OPEN_LABEL_DEG if measured_deg >= GRIPPER_OPEN_ABOVE_DEG else GRIPPER_CLOSED_DEG


def free_gripper(follower, on, official_kp):
    """Hand-operated jaws (kp 0, light drive damping) or powered control (b601_gripper squeeze law)."""
    motor = follower.motors["gripper"]
    if not isinstance(motor, GripMotor):
        raise RuntimeError("夹爪没有装上限力控制（b601_gripper.install），不能拖动示教。")
    motor.hand_kd = TEACH_GRIPPER_DRIVE_KD if on else None
    follower.config.gripper_mit_kp = 0.0 if on else official_kp


class JawControl:
    """Gripper during a take. free: the hand moves the jaws (kp 0, light damping, kept in range);
    held: A pressed, the motor closes them and squeezes at GRIP_TORQUE_NM; opening: space."""

    def __init__(self, follower, official_kp):
        self.follower, self.official_kp = follower, official_kp
        self.mode, self.since = "free", 0.0
        self.still = 0
        self.previous = None
        self.hold_angle = None
        self.settled = False

    def _switch(self, mode, now):
        self.mode, self.since, self.still = mode, now, 0

    def label(self, jaw):
        """Gripper action label: the motor command while it closes or opens, else the angle rule."""
        if self.mode == "held":
            return GRIPPER_CLOSED_DEG
        if self.mode == "opening":
            return GRIPPER_OPEN_LABEL_DEG
        return gripper_label(jaw)

    def update(self, jaw, keys, now):
        """Returns (jaw target in motor degrees, messages)."""
        messages = []
        moved = 0.0 if self.previous is None else abs(jaw - self.previous)
        self.previous = jaw
        if any(k.lower() == "a" for k in keys) and self.mode in ("free", "opening"):
            self._switch("held", now)
            self.hold_angle, self.settled = jaw, False
            messages.append(f"夹爪：电机合拢中（夹紧力矩 {GRIP_TORQUE_NM:g} N·m）……")
        elif " " in keys and self.mode in ("free", "held"):
            self._switch("opening", now)
            messages.append("夹爪：电机张开中……")
        if self.mode == "held":
            self.hold_angle = min(self.hold_angle, jaw)
            self.still = self.still + 1 if moved < SETTLED_STEP_DEG else 0
            if not self.settled and self.still >= SETTLED_FRAMES:
                self.settled = True
                messages.append(f"夹爪：已夹住（{jaw:.0f}°），手可以离开夹爪；放好后按空格张开")
            if self.settled and jaw > self.hold_angle + RELEASE_PULL_DEG:
                self._switch("free", now)
                messages.append("夹爪：被手掰开，改回手动")
        elif self.mode == "opening":
            if jaw >= AUTO_OPEN_DONE_DEG or now - self.since > AUTO_OPEN_TIMEOUT_S:
                self._switch("free", now)
                messages.append("夹爪：已张开，改回手动；抬起夹爪后按 Q")
        if self.mode == "free":
            free_gripper(self.follower, True, self.official_kp)
            low, high = GRIPPER_FREE_RANGE_DEG
            target = rf.clamp(jaw, low, high)
            # Outside the free range the gripper's position loop pulls the jaws back to its edge.
            self.follower.config.gripper_mit_kp = 0.0 if target == jaw else self.official_kp
            if target != jaw:
                self.follower.motors["gripper"].hand_kd = None
            return target, messages
        free_gripper(self.follower, False, self.official_kp)
        return (GRIPPER_CLOSED_DEG if self.mode == "held" else GRIPPER_OPEN_LABEL_DEG), messages


def scale_gravity(follower, scale):
    """Scale the plugin's own gravity feed-forward (send_action calls _gravity_feedforward each time)."""
    official = type(follower)._gravity_feedforward.__get__(follower)
    follower._gravity_feedforward = lambda: {name: scale * tau for name, tau in official().items()}


def blend(stiff, free, b):
    return {j: stiff[j] + b * (free[j] - stiff[j]) for j in ARM}


def hold_command(pose, gripper_target, direction):
    action = {f"{j}.pos": pose[j] / direction[j] for j in ARM}
    action["gripper.pos"] = gripper_target / direction["gripper"]
    return action


def teach(_leader, power, cameras, writer, reference):
    follower = power.follower
    if not follower._gravity_pairing:
        raise RuntimeError("官方重力补偿没有生效（URDF 模型未加载），不能进入拖动模式。")
    limits = follower.config.joint_limits
    direction = follower.config.joint_directions
    scale_gravity(follower, GRAVITY_SCALE)
    # Holding and returning use the official position gains of normal control (J2/J3 kp 150), with the
    # gravity feed-forward on top. The plugin's gravity gains (J2/J3 kp 50) left up to ~1.7 deg of
    # error, more than the 1.5 deg the return needs to finish, so the return would time out.
    stiff_kp = {joint: float(follower.config.mit_kp[joint]) for joint in ARM}
    stiff_kd = {joint: float(follower.config.mit_kd[joint]) for joint in ARM}
    gripper_kp = float(follower.config.gripper_mit_kp)
    free_kp = dict.fromkeys(ARM, 0.0)
    black_overhead = np.zeros((cameras["overhead"].height, cameras["overhead"].width, 3), dtype=np.uint8)

    initial = rf.read_follower(follower)
    origin = rf.checked_start_origin(initial, limits)
    rf.check_start_pose(initial, reference)
    if initial["gripper"] > rf.FOLLOWER_GRIPPER_CLOSED_DEG:
        raise rf.StartPoseNotReady(f"从臂夹爪没有合拢（J7 实测 {initial['gripper']:.1f}°，要小于 "
                                   f"{rf.FOLLOWER_GRIPPER_CLOSED_DEG:g}°）。请先用手把从臂夹爪合上。")
    camera_frames(cameras, overhead_placeholder=black_overhead)
    read_keys()  # drop keys typed before the take
    writer.check()

    frame_index = missing_frames = 0
    pending = None
    hold = None
    jaws = None
    stop_key = None
    keep_powered = False
    last_command = None   # motor degrees of the last command sent, for a powered return after an error
    stage = "enable_follower"
    try:
        power.enable()
        # Hold where it rests with the official stiff gains, then fade the position loop out.
        start = perf_counter()
        while (elapsed := perf_counter() - start) < ENTER_HOLD_S + ENTER_BLEND_S:
            if ESCAPE in read_keys():
                stop_key = ESCAPE
                break
            b = smoothstep((elapsed - ENTER_HOLD_S) / ENTER_BLEND_S)
            set_gains(follower, blend(stiff_kp, free_kp, b), blend(stiff_kd, TEACH_KD, b))
            follower.send_action(hold_command(origin, origin["gripper"], direction))
            last_command = dict(origin)
            sleep(PERIOD)
        if stop_key is None:
            jaws = JawControl(follower, gripper_kp)
            print(TEACH_START_PROMPT, flush=True)
        epoch = perf_counter()
        while stop_key is None:
            keys = read_keys()
            if ESCAPE in keys:
                stop_key = ESCAPE
                break
            if any(k.lower() == "q" for k in keys):
                stop_key = "q"
                break
            cycle_start, wall_time = perf_counter(), time_ns()
            stage = "read_follower"
            polled_joint, poll_ms = None, None
            if frame_index % 2 == 0:
                # The adapter can return cached positions. Check fresh CAN replies in turn.
                polled_joint = JOINTS[(frame_index // 2) % len(JOINTS)]
                poll_start = perf_counter()
                rf.read_follower_joint(follower, polled_joint)
                poll_ms = (perf_counter() - poll_start) * 1000
            observation = follower.get_observation()
            follower_time = perf_counter()
            pose, feedback = {}, {}
            for joint in JOINTS:
                fields = [observation[f"{joint}.{suffix}"] for suffix in ("pos", "vel", "torque")]
                state = follower.motors[joint].get_state()
                if state is None or not all(map(math.isfinite, fields)):
                    raise RuntimeError(f"从臂 {rf.joint_label(joint)} 未读到有效反馈")
                pose[joint], feedback[joint] = fields[0], state
            stage = "read_cameras"
            images, image_times = camera_frames(cameras, overhead_placeholder=black_overhead)
            stage = "send_action"
            # Free arm; a soft spring only beyond a software limit (the rest pose sits on J2/J3 limits).
            kp, target = {}, {}
            for joint in ARM:
                lower, upper = limits[joint]
                if pose[joint] < lower:
                    kp[joint], target[joint] = LIMIT_SPRING_KP, lower
                elif pose[joint] > upper:
                    kp[joint], target[joint] = LIMIT_SPRING_KP, upper
                else:
                    kp[joint], target[joint] = 0.0, pose[joint]
            set_gains(follower, kp, TEACH_KD)
            jaw_target, messages = jaws.update(pose["gripper"], keys, perf_counter())
            for message in messages:
                print(message, flush=True)
            follower.send_action(hold_command(target, jaw_target, direction))
            last_command = dict(target, gripper=jaw_target)
            send_time = perf_counter()
            stage = "recording_queue"
            writer.check()
            if pending is not None:
                # The previous frame's action: where the hand took the arm and the jaws by now.
                previous_observation, previous_row = pending
                sent = {joint: pose[joint] for joint in ARM}
                sent["gripper"] = jaws.label(pose["gripper"])
                action = {f"{joint}.pos": sent[joint] / direction[joint] for joint in JOINTS}
                writer.submit(previous_observation, action, previous_row + [sent[joint] for joint in JOINTS])
                frame_index += 1
            overhead_time = image_times["overhead"]
            missing = overhead_time is None
            missing_frames += int(missing)
            row = [
                frame_index, wall_time, cycle_start - epoch, follower_time - epoch, send_time - epoch,
                image_times["wrist"] - epoch, None if missing else overhead_time - epoch, int(not missing),
                *(observation[f"{joint}.{suffix}"] for suffix in ("pos", "vel", "torque") for joint in JOINTS),
                *(kp[joint] for joint in ARM), None,
                *(getattr(feedback[joint], "status_code") for joint in JOINTS),
                *(getattr(feedback[joint], "t_mos") for joint in JOINTS),
                jaws.label(pose["gripper"]), rf.joint_label(polled_joint) if polled_joint is not None else None,
                poll_ms,
            ]
            pending = (observation | images, row)
            sleep(max(0.0, PERIOD - (perf_counter() - cycle_start)))
        if stop_key == "q":
            # Freeze where the hand left the arm and fade the official stiff gains back in.
            stage = "hold_after_q"
            measured = rf.read_follower(follower)
            # Clamp without refusing: a hand may have pushed a joint a little past a soft limit.
            hold = {joint: rf.clamp(measured[joint], *limits[joint]) for joint in JOINTS}
            # Jaws not fully open count as closed (same rule as the label): command fully closed, so a part
            # still in them is squeezed and the return keeps it instead of timing out on the jaws. Open
            # jaws stay where they are and close on the way back.
            if hold["gripper"] < GRIPPER_OPEN_ABOVE_DEG:
                hold["gripper"] = GRIPPER_CLOSED_DEG
            free_gripper(follower, False, gripper_kp)
            current_kp = dict(follower.config.gravity_mit_kp)
            current_kd = dict(follower.config.gravity_mit_kd)
            start = perf_counter()
            while (elapsed := perf_counter() - start) < LEAVE_BLEND_S:
                if ESCAPE in read_keys():
                    stop_key = ESCAPE
                    break
                b = smoothstep(elapsed / LEAVE_BLEND_S)
                set_gains(follower, blend(current_kp, stiff_kp, b), blend(current_kd, stiff_kd, b))
                follower.send_action(hold_command(hold, hold["gripper"], direction))
                last_command = dict(hold)
                sleep(PERIOD)
            keep_powered = stop_key == "q" and frame_index > 0
    except BaseException as exc:
        exc.recording_context = {"stage": stage, "frame_index": frame_index, "detected_unix_ns": time_ns()}
        # Not an emergency: the finally below stiffens the arm on the last pose it was told, and record_session
        # brings it home under torque (rf.return_after_error) instead of letting it drop.
        keep_powered = rf.keep_for_return(exc, last_command, origin)
        raise
    finally:
        # Everything after this (return, retries) uses the official stiff gains and gripper control.
        set_gains(follower, stiff_kp, stiff_kd)
        free_gripper(follower, False, gripper_kp)
        if not keep_powered:
            try:
                power.disable()
            except BaseException as exc:
                exc.recording_context = {"stage": "disable_follower", "frame_index": frame_index,
                                         "detected_unix_ns": time_ns()}
                raise
    # The last frame has no "next pose" and is dropped.
    return rf.Take(frame_index, missing_frames, origin, stop_key, hold if keep_powered else None)


def main():
    logging.basicConfig(level=logging.WARNING)
    # With the jaws moved by hand (gripper kp 0) the plugin keeps reporting "open-stall, cutting
    # torque" for a torque that is zero anyway; keep the console readable.
    logging.getLogger("lerobot_robot_seeed_b601.seeed_b601_rs_follower").setLevel(logging.ERROR)
    try:
        if not sys.stdin.isatty():
            raise RuntimeError("请在本机终端运行或双击 teach.cmd，以便随时按 Esc 停止。")
        watch_web_parent("teach")   # started from the 现场采集 page: wind down safely if the page goes away
        print("B601-RS  |  拖动示教采集（Seeed 官方重力补偿）")
        print(f"任务：{rf.TASK.title}（{rf.TASK.name}）  录像目录：{rf.TASK.recordings_dir}")
        print("请关闭其他机械臂控制程序，清空从臂活动范围，并确认能立即急停或断电。")
        task = rf.ask_task()
        if task is None:
            return 0
        with rf.connect_follower_disabled(gravity=True) as power, connect_cameras(optional_overhead=True) as cameras:
            rf.record_session(None, power, cameras, task, take_fn=teach, header=TEACH_COLUMNS,
                              ready_prompt=READY_PROMPT)
        return 0
    except (KeyboardInterrupt, EOFError):
        return 0
    except Exception as exc:
        print(f"采集已退出：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
