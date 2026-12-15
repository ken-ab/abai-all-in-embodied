"""Jaw squeeze for the B601-RS (RS00 gripper motor), replacing the plugin's grasp torque cap.

Seeed plugin 1.0.5 (SeeedB601RSFollower.mit_output_torque_limit) drives the jaws in torque mode:
12 N·m/rad × position error, capped at 3.5 N·m while they move and at a 1.0 N·m "hold" once stalled.
"Stalled" is a speed below 0.25 rad/s taken from two position readings over an assumed 20 ms. The
loops here run at 25-50 Hz and the jaw reading jitters by ~0.5° per frame, so a jaw closed on a part never
counts as stalled: the jaws keep squeezing a hard part at 2.3-2.9 N·m for as long as they hold it,
enough to make it spring out.

Here, whenever the jaws are told to close by more than CLOSE_BAND_DEG, they push with a constant
GRIP_TORQUE_NM, so the squeeze on a part is exactly that whatever its size. The motor's drive damping
(the plugin always sends 1.5) is lowered meanwhile so they still close at a useful speed. Near the
target, and when opening (including the plugin's open-stall cut-off), the plugin's own law runs, with
its closing side capped at GRIP_TORQUE_NM as well.

install(follower) is called right after connecting (rebot_follow.connect_follower_disabled), so hand
guiding, leader-follower takes, returns and later policy runs all close the jaws the same way.
"""

import math

from b601_task import ConfigError, current_task

# Squeeze on a part, from the task (task.yaml gripper.grip_torque_nm). 0.8 holds a small hard part;
# the plugin means 1.0 but gives 2.3-2.9 (too tight). The plugin itself caps moving jaws at 3.5 N·m.
GRIP_TORQUE_NM = float(current_task().gripper.grip_torque_nm)
if not 0.1 <= GRIP_TORQUE_NM <= 3.0:
    raise ConfigError(f"夹爪合拢力 gripper.grip_torque_nm = {GRIP_TORQUE_NM} N·m 超出 0.1–3.0 的范围，请检查任务配置。")
CLOSE_BAND_DEG = 3.0       # closing by more than this: constant-torque squeeze
CLOSE_DRIVE_KD = 0.4       # drive damping while closing: ~(0.8-0.25)/0.4 ≈ 1.4 rad/s ≈ 80°/s
PLUGIN_DRIVE_KD = 1.5      # what the plugin sends (send_mit(0, 0, 0, 1.5, tau))


class GripMotor:
    """The jaw motor with its drive damping chosen here instead of the plugin's fixed 1.5.

    hand_kd: set while a hand moves the jaws (b601_teach free mode); otherwise the damping follows
    the squeeze state that SoftGrip leaves in `closing`."""

    def __init__(self, motor):
        self._motor = motor
        self.hand_kd = None
        self.closing = False

    def __getattr__(self, name):
        return getattr(self._motor, name)

    def drive_kd(self, requested):
        if self.hand_kd is not None:
            return self.hand_kd
        return CLOSE_DRIVE_KD if self.closing else requested

    def send_mit(self, pos, vel, kp, kd, tau):
        return self._motor.send_mit(pos, vel, kp, self.drive_kd(kd), tau)


class SoftGrip:
    """Stands in for follower.mit_output_torque_limit(motor, pos_target) -> feed-forward torque."""

    def __init__(self, follower):
        self.follower = follower
        self.plugin = type(follower).mit_output_torque_limit.__get__(follower)
        self.last = None   # (target_rad, state_rad, torque) of the last call, for logging

    def __call__(self, motor, pos_target):
        torque = self.plugin(motor, pos_target)   # keeps its filters, open-stall guard and polling
        grip = motor if isinstance(motor, GripMotor) else None
        if torque is None:
            if grip is not None:
                grip.closing = False
            return None
        state = motor.get_state()
        hand = float(self.follower.config.gripper_mit_kp) <= 0.0
        closing = (not hand and state is not None
                   and pos_target - state.pos < -math.radians(CLOSE_BAND_DEG))
        if closing:
            torque = -GRIP_TORQUE_NM
        else:
            torque = max(torque, -GRIP_TORQUE_NM)
        if grip is not None:
            grip.closing = closing
        self.last = (pos_target, None if state is None else state.pos, torque)
        return torque


def install(follower):
    """Wrap the jaw motor and replace the plugin's torque cap on this follower (idempotent)."""
    motor = follower.motors["gripper"]
    if not isinstance(motor, GripMotor):
        follower.motors["gripper"] = GripMotor(motor)
    if not isinstance(getattr(follower, "mit_output_torque_limit", None), SoftGrip):
        follower.mit_output_torque_limit = SoftGrip(follower)
    return follower.motors["gripper"]
