"""25 Hz executor for action chunks from a policy server: when to ask for a new chunk, how to switch to it, how
fast to move.

Why this exists. The simplest loop (ask again as soon as a reply is back, clip every joint on its own) makes the
arm stutter:
  * Consecutive chunks disagree by a degree or two (joint-space norm) at the tick where one takes over from
    the other, even when the arm is not lagging: every chunk is sampled independently.
  * Asking again as soon as a reply is back, with short chunks and a delay of some ten ticks, lets a chunk run
    only a dozen ticks, so the robot switches two or three times a second, right in the visible band.
  * A tight per-axis clip turns each seam into several joints reversing at once (the speed dips right after
    every switch) and bends the path away from the model's direction.

What this executor does instead:
  1. Rate limit as a safety net only: the arm step is scaled as one vector (direction kept) so that no joint
     exceeds its own per-tick limit (defaults below; your own go in task.yaml); the gripper has its own limit.
     At a switch the old and the new plan are cross-faded over `crossfade_ticks`.
  2. Each chunk runs for about `execute_ticks` ticks. The next request is sent `delay + margin` ticks before
     that, so the reply lands when it is needed instead of whenever inference happens to finish. With a
     50-row chunk this is ~1 switch per second; with 25 rows it degrades to what the horizon allows.
  3. RTC context for the server: the commands this executor will issue from the observation tick on (what
     the robot really does while the new chunk is computed), the estimated delay and the overlap length.
     The server guides the new chunk to agree with them (b601 RTC protocol v2, any horizon).

Every position here is in motor degrees (adapter action x joint direction; gripper last, x6). The caller owns
the clock (`elapsed_tick`), the robot and the inference thread. Call order per control tick:

    if reply is done:            executor.receive(tick, reply_actions)      (or executor.cancel_request())
    if executor.should_request(tick):
        context = executor.begin_request(tick)  # capture images + state for this same tick
        submit(observation, executor.wire_rtc(context))
    command, record = executor.step(tick)       # send `command`, log `record`

Before enabling the motors: context = begin_request(0), blocking inference, install_initial(actions).
"""

from collections import deque
from dataclasses import dataclass
import math

import numpy as np

RTC_KEY = "b601_rtc"
RTC_PROTOCOL = "pi05-inference-rtc-v2"   # v2: horizon taken from the server; prefix = commands to be issued

# Per-tick limits in motor degrees. They only catch outliers: normal motion has to stay below them, or the arm
# gets several times slower than the demonstrations.
# For your own data: about the 99.9th percentile of the per-tick action change in your demonstrations, rounded
# up a little (task.yaml inference.executor: arm_max_step_deg, gripper_max_step_deg).
DEFAULT_ARM_STEP_DEG = (1.2, 4.0, 1.8, 3.6, 1.4, 1.2)
DEFAULT_GRIPPER_STEP_DEG = 18.0


def elapsed_tick(now, started, fps):
    return max(0, int(math.floor((now - started) * fps + 1e-7)))


@dataclass(frozen=True)
class ExecutorConfig:
    horizon: int = 50                 # rows per chunk; must match the served model
    execute_ticks: int = 25           # aim: ticks each chunk runs before the next one takes over
    crossfade_ticks: int = 8          # 0 = hard switch
    request_margin_ticks: int = 2     # ask this much earlier than the delay estimate says
    arm_max_step_deg: tuple = DEFAULT_ARM_STEP_DEG
    gripper_max_step_deg: float = DEFAULT_GRIPPER_STEP_DEG
    rtc: bool = True
    delay_window: int = 10            # replies used for the delay estimate
    delay_percentile: float = 95.0
    bootstrap_delay_ticks: int = 8    # until the first non-initial reply (8 ticks = 320 ms)

    def __post_init__(self):
        if self.horizon < 2 or not 1 <= self.execute_ticks <= self.horizon:
            raise ValueError("Need horizon >= 2 and 1 <= execute_ticks <= horizon")
        if self.crossfade_ticks < 0 or self.request_margin_ticks < 0 or self.bootstrap_delay_ticks < 0:
            raise ValueError("Tick counts must be non-negative")
        steps = np.asarray(self.arm_max_step_deg, float)
        if steps.shape != (6,) or not (np.isfinite(steps).all() and (steps > 0).all()):
            raise ValueError("arm_max_step_deg needs six positive limits")
        if not (math.isfinite(self.gripper_max_step_deg) and self.gripper_max_step_deg > 0):
            raise ValueError("gripper_max_step_deg must be positive")
        if not 0 < self.delay_percentile <= 100 or self.delay_window < 1:
            raise ValueError("Invalid delay estimator settings")


class DelayEstimator:
    """Ticks from observation to a usable reply: a high percentile of recent replies.

    The pre-enable request is not counted (connection set-up / cold start: it would inflate a
    max-based estimate for good)."""

    def __init__(self, window, percentile, bootstrap):
        self.history = deque(maxlen=window)
        self.percentile = percentile
        self.bootstrap = int(bootstrap)

    def observe(self, ticks):
        self.history.append(max(0, int(ticks)))

    @property
    def ticks(self):
        if not self.history:
            return self.bootstrap
        return int(math.ceil(np.percentile(np.asarray(self.history, float), self.percentile) - 1e-9))


class Chunk:
    """Row k belongs to tick observation_tick + k (never arrival + k)."""

    def __init__(self, request_id, observation_tick, actions, arrival_tick, sampling):
        self.request_id, self.observation_tick = request_id, int(observation_tick)
        self.actions, self.arrival_tick, self.sampling = actions, int(arrival_tick), sampling

    @property
    def end_tick(self):  # exclusive
        return self.observation_tick + len(self.actions)

    def row(self, tick):
        index = int(tick) - self.observation_tick
        return self.actions[index] if 0 <= index < len(self.actions) else None


class ChunkExecutor:
    def __init__(self, config, direction, lower, upper, command):
        self.config = config
        self.direction = np.asarray(direction, float)
        self.lower, self.upper = np.asarray(lower, float), np.asarray(upper, float)
        if not (self.direction.shape == self.lower.shape == self.upper.shape == (7,)):
            raise ValueError("Seven joint directions and limits expected")
        self.arm_step = np.asarray(config.arm_max_step_deg, float)
        self.command = self._finite7(command, "command")
        self.delay = DelayEstimator(config.delay_window, config.delay_percentile, config.bootstrap_delay_ticks)
        self.active = None            # Chunk being executed
        self.switch_tick = None       # tick the active chunk took over
        self.fade = None              # old plan for the first crossfade ticks after a switch (motor deg)
        self.pending = None           # context of the request in flight
        self.next_request_id = 0
        self.requests = []            # one record per request (no previous_actions; see wire_rtc)

    # ------------------------------------------------------------------ conversions and checks
    @staticmethod
    def _finite7(values, name):
        values = np.asarray(values, float)
        if values.shape != (7,) or not np.isfinite(values).all():
            raise ValueError(f"{name}: seven finite motor angles expected")
        return values.copy()

    def to_motor(self, actions_adapter):
        actions = np.asarray(actions_adapter, float)
        if actions.shape != (self.config.horizon, 7) or not np.isfinite(actions).all():
            raise ValueError(f"Expected finite {self.config.horizon}x7 actions, got {actions.shape}")
        return actions * self.direction

    def to_adapter(self, motor):
        return np.asarray(motor, float) / self.direction

    # ------------------------------------------------------------------ the plan and the limiter
    def planned(self, tick):
        """Position the plan asks for at `tick` (before the limiter), or None when no chunk covers it."""
        if self.active is None:
            return None
        new = self.active.row(tick)
        if self.fade is not None:
            i = int(tick) - self.switch_tick
            if 0 <= i < len(self.fade):
                if new is None:
                    return self.fade[i].copy()
                w = (i + 1) / (len(self.fade) + 1)
                return (1 - w) * self.fade[i] + w * new
        return None if new is None else new.copy()

    def limit(self, last, proposed):
        """Joint limits, then one scale factor for the arm step (direction kept), gripper on its own."""
        target = np.clip(proposed, self.lower, self.upper)
        step = target - last
        ratio = float(np.max(np.abs(step[:6]) / self.arm_step))
        scale = 1.0 if ratio <= 1.0 else 1.0 / ratio
        step[:6] *= scale
        step[6] = np.clip(step[6], -self.config.gripper_max_step_deg, self.config.gripper_max_step_deg)
        return np.clip(last + step, self.lower, self.upper), scale

    def predicted_commands(self, tick, count=None):
        """Commands this executor would issue for tick, tick+1, ... if no new chunk arrived (motor deg)."""
        count = self.config.horizon if count is None else count
        last, out = self.command.copy(), []
        for k in range(count):
            proposed = self.planned(tick + k)
            last, _ = self.limit(last, last if proposed is None else proposed)
            out.append(last.copy())
        return np.asarray(out)

    # ------------------------------------------------------------------ scheduling
    def should_request(self, tick):
        if self.pending is not None:
            return False
        if self.active is None:
            return True
        margin, delay = self.config.request_margin_ticks, self.delay.ticks
        wanted = min(self.switch_tick + self.config.execute_ticks, self.active.end_tick - margin)
        return int(tick) >= wanted - delay - margin

    def begin_request(self, tick):
        """Call in the tick whose images/state go into the request. Returns its context."""
        if self.pending is not None:
            raise RuntimeError("A request is already in flight")
        tick, horizon, delay = int(tick), self.config.horizon, self.delay.ticks
        context = {"request_id": self.next_request_id, "observation_tick": tick, "inference_delay": delay,
                   "sampling": "plain", "rtc_fallback_reason": None, "prefix_horizon": 0}
        self.next_request_id += 1
        if self.active is None:
            context["rtc_fallback_reason"] = "no_previous_chunk"
        elif not self.config.rtc:
            context["rtc_fallback_reason"] = "rtc_disabled"
        else:
            overlap = max(0, min(horizon, self.active.end_tick - tick))
            if 2 * delay > horizon:        # RTC needs d <= s <= H - d
                context["rtc_fallback_reason"] = "delay_exceeds_half_horizon"
            elif overlap <= delay:
                context["rtc_fallback_reason"] = "old_chunk_ends_before_reply"
            else:
                context.update(sampling="rtc", prefix_horizon=overlap,
                               previous_actions=self.to_adapter(self.predicted_commands(tick)).astype(np.float32))
        self.pending = context
        return context

    @staticmethod
    def wire_rtc(context):
        """The request field for the server, or None for plain sampling."""
        if context.get("sampling") != "rtc":
            return None
        return {"protocol": RTC_PROTOCOL, "request_id": context["request_id"],
                "observation_tick": context["observation_tick"], "inference_delay": context["inference_delay"],
                "prefix_horizon": context["prefix_horizon"], "previous_actions": context["previous_actions"]}

    def cancel_request(self, reason):
        if self.pending is not None:
            record = {k: v for k, v in self.pending.items() if k != "previous_actions"}
            self.requests.append({**record, "used": False, "discard_reason": reason})
        self.pending = None

    def install_initial(self, actions_adapter):
        """The blocking pre-enable reply (its latency is not used for the delay estimate)."""
        context, self.pending = self.pending, None
        if context is None or context["observation_tick"] != 0:
            raise RuntimeError("install_initial needs begin_request(0) first")
        self.active = Chunk(context["request_id"], 0, self.to_motor(actions_adapter), 0, context["sampling"])
        self.switch_tick, self.fade = 0, None
        self.requests.append({**{k: v for k, v in context.items() if k != "previous_actions"},
                              "arrival_tick": 0, "used": True, "initial": True})

    def receive(self, tick, actions_adapter):
        """The reply to the pending request arrived during `tick`: switch to it now (time-aligned)."""
        context, self.pending = self.pending, None
        if context is None:
            raise RuntimeError("No request in flight")
        tick = int(tick)
        age = tick - context["observation_tick"]
        self.delay.observe(age)
        record = {**{k: v for k, v in context.items() if k != "previous_actions"},
                  "arrival_tick": tick, "age_ticks": age}
        chunk = Chunk(context["request_id"], context["observation_tick"], self.to_motor(actions_adapter),
                      tick, context["sampling"])
        new = chunk.row(tick)
        if new is None:
            self.requests.append({**record, "used": False, "discard_reason": "expired_on_arrival"})
            return self.requests[-1]
        old = self.planned(tick)
        record["seam_vs_old_plan_deg"] = None if old is None else float(np.linalg.norm(new[:6] - old[:6]))
        record["seam_vs_command_deg"] = float(np.linalg.norm(new[:6] - self.command[:6]))
        if context["sampling"] == "rtc":
            # How closely the frozen part (rows the robot executed while waiting) follows the prefix.
            frozen = min(age, len(context["previous_actions"]))
            if frozen > 0:
                sent = context["previous_actions"][:frozen] * self.direction
                record["rtc_frozen_error_deg"] = float(np.max(np.linalg.norm(chunk.actions[:frozen, :6] - sent[:, :6], axis=1)))
        n = self.config.crossfade_ticks
        if n:
            # Old plan for the next n ticks; where it has run out (a late reply), fade from the held command.
            fade = []
            for k in range(n):
                p = self.planned(tick + k)
                fade.append(self.command.copy() if p is None else p)
            self.fade = np.asarray(fade)
        else:
            self.fade = None
        if self.active is not None:
            record["previous_ran_ticks"] = tick - self.switch_tick
        self.active, self.switch_tick = chunk, tick
        self.requests.append({**record, "used": True})
        return self.requests[-1]

    # ------------------------------------------------------------------ one control tick
    def step(self, tick):
        tick = int(tick)
        proposed = self.planned(tick)
        hold = proposed is None
        if hold:
            proposed = self.command
        command, scale = self.limit(self.command, proposed)
        row = None if self.active is None else tick - self.active.observation_tick
        in_fade = self.fade is not None and 0 <= tick - self.switch_tick < len(self.fade)
        record = {"controller_tick": tick, "source_request_id": None if self.active is None else self.active.request_id,
                  "action_index": None if hold else row, "hold": hold, "crossfade": in_fade,
                  "limit_scale": scale, "limited": scale < 1.0 or abs(command[6] - np.clip(proposed[6], self.lower[6], self.upper[6])) > 1e-9,
                  "proposed_motor_deg": proposed.tolist(), "target_motor_deg": command.tolist()}
        self.command = command
        return command.copy(), record
