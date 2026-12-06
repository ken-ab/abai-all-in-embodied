"""模型推理采集（B601-RS）：推理服务给出的动作控制从臂，按 H 拖动接管（手扶从臂纠正）、再按 H 交回；每条结束标注成功 / 失败。

Policy: your own inference service (which model, which weights and which machine are yours to choose), speaking
the wire format of b601_policy_client.py (docs/接入推理服务.md). It listens on this PC, or on another machine
reached through an SSH tunnel (task.yaml inference: ssh_host, remote_port, server.port; the tunnel is started
here when nothing listens locally yet). Chunks run through b601_chunk_executor (task.yaml inference.executor):
e.g. each ~25 of its 50 rows, an 8-tick crossfade at switches, a whole-vector rate limit only as a safety net,
RTC guidance when the server offers it.

Takeover (H): hand guiding, as in b601_teach.py. The follower is connected with the plugin's gravity model
loaded, but model control runs with gravity_compensation off, i.e. on exactly the position-control path of the
leader-follower demonstrations. On H the gravity feed-forward ramps in (the command drops by the gravity sag it
replaces, so nothing jumps), then the arm stiffness fades to zero and the hand moves the arm; jaws: space opens,
A closes with the limited squeeze (b601_teach.JawControl). H again locks the arm where the hand left it (stiffness
back, then the feed-forward fades out while the command takes over the sag), and a fresh chunk is requested.
The leader arm is not used: it rests folded while the follower is stretched out, so relative joint following
would not be intuitive for a takeover.
Recorded action while the hand drives: the measured pose one frame ahead (pose + velocity * 40 ms) plus the
sag that position control needs to hold it (gravity torque / kp), so it means what a demonstration command means.

Overhead camera lost (no frame for 0.5 s): the policy never sees the black placeholder. The arm stops where it is,
powered, and waits: Enter asks for a new chunk once the picture is back, H takes over by hand, Q returns and ends.
A take does not start without the picture.

Recording matches the demonstrations (same LeRobot features: observation.state = follower feedback, action =
the command actually sent / joint direction, task text). Extra per-frame telemetry says who drove the frame
(model, human, hold) and which chunk row, crossfade and limiter state. Per batch: rollout-episodes.jsonl
(outcome label, interventions, request statistics); per episode: rollout-episode-XXXXXX.json (every request and
every tick record of the executor).

    python b601_rollout.py              # with the arm (the operator must stand by the e-stop)
    python b601_rollout.py --dry-run    # follower connected but never enabled: commands only logged
    python b601_rollout.py --no-robot   # no arm at all: saved start pose as the state, real cameras + policy
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import logging
import math
from pathlib import Path
import socket
import subprocess
import sys
import threading
from time import perf_counter, sleep, time_ns

import numpy as np

import rebot_follow as rf
from b601_chunk_executor import ChunkExecutor, ExecutorConfig, elapsed_tick
from b601_keys import KEYS
from b601_parent_watch import watch_web_parent
from b601_task import current_rig
from b601_teach import (ENTER_BLEND_S, GRAVITY_SCALE, GRIPPER_CLOSED_DEG, GRIPPER_OPEN_ABOVE_DEG, LEAVE_BLEND_S,
                        LIMIT_SPRING_KP, TEACH_KD, JawControl, blend, free_gripper, set_gains, smoothstep)

JOINTS = rf.JOINTS
ARM = JOINTS[:-1]
FPS, PERIOD, ESCAPE = rf.FPS, rf.PERIOD, rf.ESCAPE
GRAVITY_RAMP_S = 0.3                # takeover: feed-forward in, at full stiffness, before the stiffness fades
GRAVITY_FADE_S = 0.3                # hand-back: feed-forward out, at full stiffness, after the lock
MAX_LEAD_DEG = 2.0                  # cap of the one-frame velocity lead in the recorded hand action
# Policy server of the task (task.yaml inference): ssh_host = ~/.ssh/config alias of the machine it runs on (key
# login, keep-alive; empty when it runs on this PC), remote_port = its port there, server.port = local end.
_INFERENCE = rf.TASK.inference
SERVER_HOST = _INFERENCE.ssh_host
SERVER_PORT = int(_INFERENCE.remote_port)
LOCAL_PORT = int(_INFERENCE.server.port)
LOCAL_HOST = _INFERENCE.server.host
INITIAL_TIMEOUT_S = 30.0            # waiting for the first chunk of a take, a reconnect included (one reply: RPC_TIMEOUT_S)
RPC_TIMEOUT_S = 5.0
FIRST_CONNECT_TIMEOUT_S = 20.0      # first connection of a session; a reconnect during a take keeps RPC_TIMEOUT_S
LATENCY_REQUESTS = 5                # latency_check, after one request that is not counted
RS_DIRECTIONS = np.array([1, 1, -1, -1, -1, 1, 6], float)   # rs follower joint directions, for checks without the arm
CAMERA_KEYS = {"overhead": "observation.images.overhead", "wrist": "observation.images.wrist"}
DRY_RUN_TASK = rf.TASK.dry_run_instruction

# The task supplies the preparation clause (capture.prompts.prepare); "输入 Q 后回车结束" is a console marker.
READY_PROMPT = (f"{rf.TASK.capture.prompts.prepare}，按 Enter 开始一条（模型控制，人站在急停旁）；"
                "输入 Q 后回车结束。")
# "俯视相机没有画面：" / "俯视相机有画面了：" are console markers (b601_web_console.COLLECTOR_MARKERS).
NO_PICTURE_PROMPT = ("俯视相机没有画面：模型已停，从臂带力停在原地，不会自己动。按 H 拖动接管，"
                     "或按 Q 结束并带力回位。Esc 立即失能（从臂会落下，请先扶住）。")
PICTURE_BACK_PROMPT = ("俯视相机有画面了：从臂还停着。手离开活动范围后按 Enter 让模型接着做；"
                       "也可以按 H 拖动接管，或按 Q 结束并带力回位。")
# Dry run: nothing holds the arm, so no text may say it does (a person who lifted it would let go).
DRY_READY_PROMPT = (f"{rf.TASK.capture.prompts.prepare}，按 Enter 开始一条空跑（只记录，从臂不上力）；"
                    "输入 Q 后回车结束。")
DRY_NO_PICTURE_PROMPT = "俯视相机没有画面：模型已停。空跑，从臂没有上力。按 H 试接管，或按 Q 结束，Esc 停止并退出。"
DRY_PICTURE_BACK_PROMPT = "俯视相机有画面了：按 Enter 让模型接着出指令。空跑，从臂没有上力。也可以按 H 试接管，或按 Q 结束。"
ROLLOUT_COLUMNS = (
    "frame_index", "unix_time_ns", "cycle_s", "follower_read_s", "send_done_s",
    "wrist_frame_s", "overhead_frame_s", "overhead_valid",
    "controller", "controller_tick", "request_id", "action_index", "crossfade", "limit_scale",
    # action_motor_deg: the dataset action in motor degrees (= sent, except the hand action while hand guiding)
    *(f"J{index}_{field}" for field in ("sent_motor_deg", "follower_deg", "follower_deg_s", "follower_torque_nm",
                                         "action_motor_deg") for index in range(1, len(JOINTS) + 1)),
)
OUTCOMES = {"1": "success", "0": "failure", "x": "invalid"}


# ------------------------------------------------------------------------------------------ policy link
def port_open(port):
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


class Tunnel:
    """ssh -L LOCAL_PORT -> server 127.0.0.1:SERVER_PORT, kept up for the whole session.

    ensure() runs before every take and before every reconnect of the policy link: when nothing listens on the
    local port (the ssh exited; without this every later take fails with WinError 10061), a new ssh is
    started. Keep-alive probes make a dead connection end within ~30 s
    instead of hanging. A tunnel someone else keeps on the port (e.g. a watchdog script) is used as it is."""

    OPTIONS = ("-o", "ExitOnForwardFailure=yes", "-o", "BatchMode=yes",
               "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3")

    def __init__(self, host=SERVER_HOST, local=LOCAL_PORT, remote=SERVER_PORT):
        self.host, self.local, self.remote, self.proc = host, local, remote, None
        self.lock = threading.Lock()
        self.restarts = 0

    def __enter__(self):
        if port_open(self.local):
            print(f"本机 {self.local} 端口上已经有服务在听（本机的推理服务，或者建好的隧道），直接使用。", flush=True)
            return self
        self.ensure()
        return self

    def ensure(self):
        """Something listens on the local port when this returns; True if an ssh had to be (re)started."""
        with self.lock:
            if port_open(self.local):
                return False
            if not self.host:
                raise RuntimeError(f"本机 {self.local} 端口没有推理服务，任务配置里也没有 inference.ssh_host，"
                                   "不知道连哪台服务器。填上 ssh_host，或自己建好隧道后加 --no-tunnel。")
            again = self.proc is not None
            if again:
                reason = self._stop()
                self.restarts += 1
                print(f"SSH 隧道断了（{reason}），正在重建……", flush=True)
            self.proc = subprocess.Popen(
                ["ssh", "-N", *self.OPTIONS, "-L", f"{self.local}:127.0.0.1:{self.remote}", self.host],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            deadline = perf_counter() + 20
            while perf_counter() < deadline:
                if self.proc.poll() is not None:
                    if port_open(self.local):    # someone else's tunnel (a watchdog) took the port meanwhile
                        return False
                    error = self.proc.stderr.read().decode(errors="replace").strip()
                    raise RuntimeError(f"SSH 隧道没建起来：{error or '未知原因'}")
                if port_open(self.local):
                    print(f"已{'重' if again else ''}建 SSH 隧道：本机 {self.local} → {self.host}:{self.remote}",
                          flush=True)
                    return True
                sleep(0.2)
            raise RuntimeError("SSH 隧道 20 秒内没建起来")

    def _stop(self):
        """End our ssh (if it still runs) and say why it was no good."""
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            return "本机端口没有响应"
        error = self.proc.stderr.read().decode(errors="replace").strip().splitlines()
        return error[-1] if error else f"ssh 已退出，代码 {self.proc.returncode}"

    def __exit__(self, *_):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()


class PolicyLink:
    """One websocket to the server, used from one worker thread. After an error the next request reconnects
    (in the worker, so the 25 Hz loop never blocks on a reconnect)."""

    def __init__(self, port=LOCAL_PORT, timeout=RPC_TIMEOUT_S, tunnel=None):
        from b601_policy_client import PolicyClient, ProtocolError
        from b601_task import ConfigError
        self.tunnel = tunnel
        self._make = lambda **options: PolicyClient(host=LOCAL_HOST, port=port, timeout=timeout, **options)
        try:
            self.client = self._make(open_timeout=FIRST_CONNECT_TIMEOUT_S)
        except ConfigError:
            raise       # the server answered, but this task does not say how to prepare its pictures
        except ProtocolError as exc:
            raise RuntimeError(f"推理服务连上了，但它发来的第一条消息不对：{exc}。接口约定见 docs/接入推理服务.md。") from exc
        except TimeoutError as exc:
            raise RuntimeError(f"连不上推理服务：等了 {FIRST_CONNECT_TIMEOUT_S:g} 秒没有回应。可能是网络太慢，也可能是服务没启动。"
                               f"先看到那台机器（{SERVER_HOST or LOCAL_HOST}）的网络通不通、快不快，再看推理服务是不是已经起来了。") from exc
        except Exception as exc:
            raise RuntimeError(f"连不上推理服务（{exc}）。先把推理服务启动起来（{SERVER_HOST or LOCAL_HOST}），等它准备好再试。"
                               "平台不带推理服务，要接你自己的，怎么接见 docs/接入推理服务.md。") from exc
        self.metadata = self.client.metadata
        self.horizon = self.client.horizon
        self.rtc = self.client.rtc_supported
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="b601-policy")

    def submit(self, images, state, rtc=None):
        images = {key: np.array(value, copy=True) for key, value in images.items()}
        state = np.array(state, dtype=np.float32, copy=True)
        return self.pool.submit(self._run, images, state, rtc)

    def _run(self, images, state, rtc):
        from b601_policy_client import TASK, prepare_observation
        if self.client is None or self.client.ws is None:
            if self.tunnel is not None:
                self.tunnel.ensure()    # a dropped tunnel is rebuilt here, in the worker, not in the 25 Hz loop
            self.client = self._make()
        started = perf_counter()
        actions, timing = self.client.infer(prepare_observation(images, state, TASK, self.client.image_prep), rtc)
        return actions, {**timing, "client_total_ms": (perf_counter() - started) * 1000}

    def _drop(self):
        if self.client is not None:
            self.client.close()
            self.client = None

    def refresh(self):
        """Before a take (arm still released): rebuild a dropped tunnel; the connection then starts afresh."""
        if self.tunnel is not None and self.tunnel.ensure():
            self.pool.submit(self._drop).result(timeout=5)

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
        if self.client is not None:
            self.client.close()


def policy_images(images):
    return {CAMERA_KEYS[name]: image for name, image in images.items() if name in CAMERA_KEYS}


alert_sound = rf.alert_sound


# ------------------------------------------------------------------------------------------ hand guiding
class HandGuide:
    """Switches the follower between the demonstrations' position control and hand guiding.

    off(): gravity_compensation False -> send_action uses mit_kp/kd and no feed-forward (the normal path).
    gains(kp, kd, scale): gravity path with these arm gains and `scale` x the official gravity torque."""

    def __init__(self, follower):
        self.follower = follower
        self.available = bool(getattr(follower, "_gravity_pairing", None))
        self.stiff_kp = {j: float(follower.config.mit_kp[j]) for j in ARM}
        self.stiff_kd = {j: float(follower.config.mit_kd[j]) for j in ARM}
        self.gripper_kp = float(follower.config.gripper_mit_kp)
        self.scale = 0.0
        self.official = None
        if self.available:
            self.official = type(follower)._gravity_feedforward.__get__(follower)   # unscaled, current pose
            follower._gravity_feedforward = lambda: {n: self.scale * t for n, t in self.official().items()}
        self.off()

    def off(self):
        self.follower.config.gravity_compensation = False
        self.scale = 0.0
        set_gains(self.follower, self.stiff_kp, self.stiff_kd)
        free_gripper(self.follower, False, self.gripper_kp)

    def gains(self, kp, kd, scale):
        set_gains(self.follower, kp, kd)
        self.scale = scale
        self.follower.config.gravity_compensation = True

    def sag(self):
        """Motor degrees that position control (stiff kp, no feed-forward) sags under gravity at the current pose:
        a command this much past the pose holds it there."""
        torque = self.official() if self.official is not None else {}
        return np.array([math.degrees(GRAVITY_SCALE * torque.get(j, 0.0) / self.stiff_kp[j]) if self.stiff_kp[j] > 0
                         else 0.0 for j in ARM] + [0.0])


def jaw_hold(jaws, jaw_deg):
    """Jaw command to keep when the arm is locked: squeezing (or nearly closed) -> closed, else where they are."""
    if jaws is None:
        return jaw_deg
    if jaws.mode == "held" or jaw_deg < GRIPPER_OPEN_ABOVE_DEG:
        return GRIPPER_CLOSED_DEG
    return jaw_deg


# ------------------------------------------------------------------------------------------ one take
class EpisodeLog:
    def __init__(self):
        self.requests, self.ticks, self.events, self.errors = [], [], [], []
        self.controller_counts = {"model": 0, "hold": 0, "human": 0, "handback": 0}
        self.started = datetime.now().astimezone().isoformat(timespec="seconds")

    def event(self, kind, frame, **data):
        self.events.append({"event": kind, "frame_index": frame, "unix_time_ns": time_ns(), **data})

    def add_requests(self, executor, epoch_tick):
        for record in executor.requests:
            self.requests.append({**record, "epoch_tick": epoch_tick})
        executor.requests = []

    def summary(self):
        used = [r for r in self.requests if r.get("used") and not r.get("initial")]
        seams = [r["seam_vs_command_deg"] for r in used if r.get("seam_vs_command_deg") is not None]
        ages = [r["age_ticks"] for r in used if "age_ticks" in r]
        model_ticks = [t for t in self.ticks if t["controller"] in ("model", "hold")]
        lost = sum(1 for e in self.events if e["event"] == "overhead_lost")
        frac = lambda key: (sum(1 for t in model_ticks if t.get(key)) / len(model_ticks)) if model_ticks else None
        takeovers = sum(1 for e in self.events if e["event"] == "takeover")
        return {
            "frames": len(self.ticks), "controller_frames": dict(self.controller_counts),
            "takeovers": takeovers, "overhead_lost": lost,
            "requests_used": len(used), "requests_discarded": sum(1 for r in self.requests if r.get("used") is False),
            "rtc_requests": sum(1 for r in self.requests if r.get("sampling") == "rtc"),
            "seam_vs_command_deg_median": float(np.median(seams)) if seams else None,
            "seam_vs_command_deg_p90": float(np.percentile(seams, 90)) if seams else None,
            "reply_age_ticks_median": float(np.median(ages)) if ages else None,
            "reply_age_ticks_p95": float(np.percentile(ages, 95)) if ages else None,
            "hold_fraction": frac("hold"), "limited_fraction": frac("limited"),
            "errors": len(self.errors),
        }


class Rollout:
    def __init__(self, link, *, dry_run=False, executor_config=None):
        self.link = link
        self.dry_run = dry_run
        self.config = executor_config or ExecutorConfig(horizon=link.horizon, rtc=link.rtc)
        self.episode = None
        self.guide = None

    def _executor(self, follower, command):
        limits, directions = follower.config.joint_limits, follower.config.joint_directions
        return ChunkExecutor(self.config, [directions[j] for j in JOINTS], [limits[j][0] for j in JOINTS],
                             [limits[j][1] for j in JOINTS], command)

    @staticmethod
    def _lock(follower, guide, jaws, direction, lower, upper):
        """Blocking: from hand guiding back to stiff position control on the spot. Returns the held command
        (motor degrees by joint) or None if Esc was pressed (the caller then disables)."""
        measured = rf.read_follower(follower)
        state = np.array([measured[j] for j in JOINTS], float)
        hold = np.clip(state, lower, upper)
        hold[-1] = jaw_hold(jaws, float(state[-1]))
        # The sag the present feed-forward is carrying, to be handed to the command as it fades.
        sag = guide.sag() * (guide.scale / GRAVITY_SCALE if GRAVITY_SCALE > 0 else 0.0)
        from_kp, from_kd = dict(follower.config.gravity_mit_kp), dict(follower.config.gravity_mit_kd)
        scale = guide.scale
        free_gripper(follower, False, guide.gripper_kp)
        target = hold
        start = perf_counter()
        while (t := perf_counter() - start) < LEAVE_BLEND_S + GRAVITY_FADE_S:
            if ESCAPE in KEYS.take():
                return None
            b = smoothstep(t / LEAVE_BLEND_S)
            fade = smoothstep((t - LEAVE_BLEND_S) / GRAVITY_FADE_S)
            guide.gains(blend(from_kp, guide.stiff_kp, b), blend(from_kd, guide.stiff_kd, b), scale * (1.0 - fade))
            target = hold + fade * sag
            follower.send_action({f"{j}.pos": target[i] / direction[i] for i, j in enumerate(JOINTS)})
            sleep(PERIOD)
        guide.off()
        target = hold + sag
        follower.send_action({f"{j}.pos": target[i] / direction[i] for i, j in enumerate(JOINTS)})
        return {j: float(target[i]) for i, j in enumerate(JOINTS)}

    def take(self, leader, power, cameras, writer, reference):
        follower = power.follower
        limits, directions = follower.config.joint_limits, follower.config.joint_directions
        direction = np.array([directions[j] for j in JOINTS], float)
        lower = np.array([limits[j][0] for j in JOINTS], float)
        upper = np.array([limits[j][1] for j in JOINTS], float)
        overhead = cameras["overhead"]
        black_overhead = np.zeros((overhead.height, overhead.width, 3), dtype=np.uint8)
        if self.guide is None or self.guide.follower is not follower:
            self.guide = HandGuide(follower)
        guide = self.guide
        guide.off()

        initial = rf.read_follower(follower)
        origin = rf.checked_start_origin(initial, limits)
        rf.check_start_pose(initial, reference)
        if initial["gripper"] > rf.FOLLOWER_GRIPPER_CLOSED_DEG:
            raise rf.StartPoseNotReady(f"从臂夹爪没有合拢（J7 实测 {initial['gripper']:.1f}°，要小于 "
                                       f"{rf.FOLLOWER_GRIPPER_CLOSED_DEG:g}°）。请先把从臂夹爪合上。")
        KEYS.take()  # drop keys typed before the take
        images, image_times = rf.camera_frames(cameras, overhead_placeholder=black_overhead)
        if image_times["overhead"] is None:
            raise rf.TakeNotStarted("俯视相机没有画面，本条没有开始：模型看不到桌面时不让它动从臂。"
                                    "检查相机的 USB 线；重新插过线要退出、重开采集程序才会恢复。")
        state = np.array([initial[j] for j in JOINTS], float)  # parameter reads: valid with the motors off
        log = self.episode = EpisodeLog()

        # First chunk while the follower is still released (blocking; the arm is not moving).
        executor = self._executor(follower, state)
        context = executor.begin_request(0)
        print("正在向推理服务请求第一段动作……", flush=True)
        try:
            self.link.refresh()
            actions, timing = self.link.submit(policy_images(images), state, executor.wire_rtc(context)).result(
                timeout=INITIAL_TIMEOUT_S)
        except Exception as exc:
            raise rf.TakeNotStarted(f"推理服务没有给出第一段动作（{exc}）。确认服务器（{SERVER_HOST or LOCAL_HOST}）上的推理服务在运行、隧道正常后") from exc
        executor.install_initial(actions)
        log.event("initial_chunk", 0, client_ms=round(timing.get("client_total_ms", 0), 1))

        frame_index = missing_frames = 0
        stop_key = None
        mode, future, epoch_tick, since = "model", None, 0, 0.0
        picture_back = False   # only used in mode "no_picture"
        command = state.copy()
        anchor = hold_pose = jaws = from_gains = None
        anchor_sag = hold_sag = np.zeros(len(JOINTS))
        last_sent = None
        keep_powered = False
        no_picture_prompt, picture_back_prompt, holding = (
            (DRY_NO_PICTURE_PROMPT, DRY_PICTURE_BACK_PROMPT, "空跑，从臂没有上力，手扶着的话别松手") if self.dry_run else
            (NO_PICTURE_PROMPT, PICTURE_BACK_PROMPT, "从臂锁定在当前位置"))
        stage = "enable_follower"
        writer.check()
        try:
            if not self.dry_run:
                power.enable()
            epoch = perf_counter()
            log.event("enabled" if not self.dry_run else "dry_run_start", 0)
            print("推理中：空跑，只记录模型的指令，从臂没有上力、不会动。H 试接管和交回，Q 结束并保存，Esc 停止并退出。"
                  if self.dry_run else
                  "推理中：模型控制从臂。H 拖动接管：约 1 秒后从臂变轻，扶住小臂或手肘把它推到位，纠正完再按 H 交回模型；"
                  "做完、夹爪松开抬起后按 Q 结束并带力回位。Esc 立即失能（从臂会落下，请先扶住）。", flush=True)
            if not self.dry_run and not guide.available:
                print("注意：官方重力补偿没有加载，本条不能拖动接管（H 无效）。", flush=True)
            while True:
                cycle, wall = perf_counter(), time_ns()
                keys = KEYS.take()
                if ESCAPE in keys:
                    stop_key = ESCAPE
                    break
                if any(k.lower() == "q" for k in keys):
                    stop_key = "q"
                    break
                toggle = any(k.lower() == "h" for k in keys)
                resume = any(k in ("\r", "\n") for k in keys)
                tick = elapsed_tick(cycle, epoch, FPS)

                stage = "read_follower"
                feedback = {}
                if self.dry_run:
                    # Motors stay off: read positions as parameters (the dataset only stores positions).
                    pose = rf.read_follower(follower)
                    observation = {f"{j}.pos": pose[j] for j in JOINTS}
                    feedback = {j: [pose[j], float("nan"), float("nan")] for j in JOINTS}
                else:
                    if frame_index % 2 == 0:
                        rf.read_follower_joint(follower, JOINTS[(frame_index // 2) % len(JOINTS)])
                    observation = follower.get_observation()
                    for joint in JOINTS:
                        fields = [observation[f"{joint}.{s}"] for s in ("pos", "vel", "torque")]
                        motor_state = follower.motors[joint].get_state()
                        if motor_state is None or not all(map(math.isfinite, fields)):
                            raise RuntimeError(f"从臂 {rf.joint_label(joint)} 未读到有效反馈")
                        feedback[joint] = fields
                follower_time = perf_counter()
                state = np.array([feedback[j][0] for j in JOINTS], float)
                stage = "read_cameras"
                images, image_times = rf.camera_frames(cameras, overhead_placeholder=black_overhead)
                blind = image_times["overhead"] is None

                stage = "control"
                now = perf_counter()
                if blind and mode in ("model", "handback"):
                    # Never feed the placeholder to the policy: drop the plan and hold the last command.
                    executor.cancel_request("overhead_lost")
                    log.add_requests(executor, epoch_tick)
                    future = None  # a reply still in flight is ignored
                    mode, picture_back = "no_picture", False
                    log.event("overhead_lost", frame_index)
                    print(no_picture_prompt, flush=True)
                    alert_sound()
                if mode == "no_picture" and picture_back == blind:
                    picture_back = not blind
                    print(picture_back_prompt if picture_back else no_picture_prompt, flush=True)
                if toggle and mode in ("model", "handback", "no_picture") and (self.dry_run or guide.available):
                    executor.cancel_request("operator_takeover")
                    log.add_requests(executor, epoch_tick)
                    future = None  # a reply still in flight is ignored
                    anchor = command.copy()
                    anchor_sag = np.zeros(len(JOINTS)) if self.dry_run else guide.sag()
                    jaws = None if self.dry_run else JawControl(follower, guide.gripper_kp)
                    if jaws is not None and anchor[-1] < GRIPPER_OPEN_ABOVE_DEG:
                        # Jaws closed (on a part or empty): they keep squeezing until space opens them.
                        jaws.mode, jaws.settled, jaws.hold_angle = "held", True, float(state[-1])
                    mode, since = "to_human", now
                    log.event("takeover", frame_index, anchor_motor_deg=anchor.tolist())
                    print("人工接管中：空跑，从臂没有上力，只做记录。再按 H 交回模型，Q 结束。" if self.dry_run else
                          "人工接管中：约 1 秒后从臂变轻，扶住小臂或手肘把它推到位（手尽量别挡腕部相机）。"
                          "夹爪：空格张开、A 合拢夹紧。纠正完按 H 交回模型，Q 结束。", flush=True)
                elif toggle and mode == "human":
                    hold_pose = np.clip(state, lower, upper)
                    hold_pose[-1] = jaw_hold(jaws, float(state[-1]))
                    hold_sag = np.zeros(len(JOINTS)) if self.dry_run else guide.sag()
                    if not self.dry_run:
                        from_gains = (dict(follower.config.gravity_mit_kp), dict(follower.config.gravity_mit_kd))
                        free_gripper(follower, False, guide.gripper_kp)
                    mode, since = "to_model", now
                    log.event("handback_lock", frame_index, hold_motor_deg=hold_pose.tolist())
                    print(f"交回模型：{holding}，等新动作到达……", flush=True)

                record = {}
                action_motor = None   # dataset action in motor degrees, when it is not the command sent
                if mode == "to_human":
                    # Feed-forward in at full stiffness (the command gives up the sag it replaces), then stiffness out.
                    t = now - since
                    ramp = smoothstep(t / GRAVITY_RAMP_S)
                    command = anchor - ramp * anchor_sag
                    if not self.dry_run:
                        b = smoothstep((t - GRAVITY_RAMP_S) / ENTER_BLEND_S)
                        guide.gains(blend(guide.stiff_kp, dict.fromkeys(ARM, 0.0), b),
                                    blend(guide.stiff_kd, TEACH_KD, b), GRAVITY_SCALE * ramp)
                    controller = "human"
                    if not self.dry_run:
                        # The command here is in the feed-forward frame; the dataset keeps the position-control
                        # meaning of the demos (pose + the sag that position control needs to hold it).
                        action_motor = np.clip(state + guide.sag(), lower, upper)
                        action_motor[-1] = command[-1]
                    if t >= GRAVITY_RAMP_S + ENTER_BLEND_S:
                        mode = "human"
                elif mode == "human":
                    controller = "human"
                    if self.dry_run:
                        command = state.copy()
                    else:
                        # Free arm; a soft spring only beyond a software limit (as in b601_teach).
                        kp, command = {}, state.copy()
                        for i, joint in enumerate(ARM):
                            if state[i] < lower[i]:
                                kp[joint], command[i] = LIMIT_SPRING_KP, lower[i]
                            elif state[i] > upper[i]:
                                kp[joint], command[i] = LIMIT_SPRING_KP, upper[i]
                            else:
                                kp[joint] = 0.0
                        guide.gains(kp, TEACH_KD, GRAVITY_SCALE)
                        jaw_target, messages = jaws.update(float(state[-1]), keys, now)
                        for message in messages:
                            print(message, flush=True)
                        command[-1] = jaw_target
                        # Where the hand takes the arm next, plus the sag position control needs to hold it there.
                        velocity = np.array([feedback[j][1] for j in JOINTS], float)
                        lead = np.clip(velocity * PERIOD, -MAX_LEAD_DEG, MAX_LEAD_DEG)
                        action_motor = np.clip(state + lead + guide.sag(), lower, upper)
                        action_motor[-1] = jaws.label(float(state[-1]))
                elif mode == "to_model":
                    # Stiffness back on the spot, then the feed-forward out while the command takes over the sag.
                    t = now - since
                    fade = smoothstep((t - LEAVE_BLEND_S) / GRAVITY_FADE_S)
                    command = hold_pose + fade * hold_sag
                    if not self.dry_run:
                        b = smoothstep(t / LEAVE_BLEND_S)
                        guide.gains(blend(from_gains[0], guide.stiff_kp, b), blend(from_gains[1], guide.stiff_kd, b),
                                    GRAVITY_SCALE * (1.0 - fade))
                    controller = "human"
                    if not self.dry_run:
                        action_motor = np.clip(state + guide.sag(), lower, upper)   # as in to_human
                        action_motor[-1] = command[-1]
                    if t >= LEAVE_BLEND_S + GRAVITY_FADE_S:
                        if not self.dry_run:
                            guide.off()
                        jaws = None
                        if blind:
                            mode, picture_back = "no_picture", False
                            log.event("overhead_lost", frame_index)
                            print(no_picture_prompt, flush=True)
                            alert_sound()
                        else:
                            executor = self._executor(follower, command)
                            epoch_tick = tick
                            context = executor.begin_request(0)
                            future = self.link.submit(policy_images(images), state, executor.wire_rtc(context))
                            mode = "handback"
                            log.event("handback_request", frame_index)
                elif mode == "no_picture":
                    controller, record = "hold", {"hold": True}
                    if resume and not blind:
                        executor = self._executor(follower, command)
                        epoch_tick = tick
                        context = executor.begin_request(0)
                        future = self.link.submit(policy_images(images), state, executor.wire_rtc(context))
                        mode = "handback"
                        log.event("overhead_resumed", frame_index)
                        print(f"交回模型：俯视画面恢复，{holding}，等新动作到达……", flush=True)
                elif mode == "handback":
                    controller = "handback"
                    if future is not None and future.done():
                        try:
                            actions, timing = future.result()
                            executor.install_initial(actions)
                            mode = "model"
                            log.event("handback", frame_index, client_ms=round(timing.get("client_total_ms", 0), 1))
                            print("推理中：模型接着出指令。空跑，从臂没有上力。" if self.dry_run else "推理中：模型重新控制从臂。", flush=True)
                        except Exception as exc:
                            executor.cancel_request(f"error: {exc}")
                            log.errors.append({"frame_index": frame_index, "error": str(exc)})
                            context = executor.begin_request(0)  # ask again, still holding
                            future = self.link.submit(policy_images(images), state, executor.wire_rtc(context))
                            print(f"交回时推理出错（{exc}），{holding}，正在重试。", flush=True)
                        else:
                            future = None
                if mode == "model":
                    rel = tick - epoch_tick
                    if future is not None and future.done():
                        try:
                            actions, timing = future.result()
                            executor.receive(rel, actions)
                            executor.requests[-1]["timing_ms"] = {
                                k: round(v, 1) for k, v in timing.items() if k.endswith("_ms") and v is not None}
                        except Exception as exc:
                            executor.cancel_request(f"error: {exc}")
                            log.errors.append({"frame_index": frame_index, "error": str(exc)})
                            if len(log.errors) <= 3 or len(log.errors) % 25 == 0:
                                print(f"推理出错（{exc}）。" + ("空跑，从臂没有上力；按 Q 结束。" if self.dry_run else
                                                             "动作用完后从臂原地保持；按 H 拖动接管，或按 Q 结束。"), flush=True)
                        future = None
                    if future is None and executor.should_request(rel):
                        context = executor.begin_request(rel)
                        future = self.link.submit(policy_images(images), state, executor.wire_rtc(context))
                    command, record = executor.step(rel)
                    controller = "hold" if record["hold"] else "model"
                log.controller_counts[controller] += 1

                stage = "send_action"
                if self.dry_run:
                    sent_motor = command.copy()
                else:
                    sent = follower.send_action({f"{j}.pos": command[i] / direction[i] for i, j in enumerate(JOINTS)})
                    sent_motor = np.array([sent[f"{j}.pos"] for j in JOINTS], float)
                    last_sent = {j: float(sent_motor[i]) for i, j in enumerate(JOINTS)}
                command = sent_motor.copy()  # what the motors were really told (max_relative_target may clip)
                send_time = perf_counter()
                if action_motor is None:
                    action_motor = sent_motor
                applied = {f"{j}.pos": action_motor[i] / direction[i] for i, j in enumerate(JOINTS)}

                overhead_time, missing = image_times["overhead"], blind
                missing_frames += int(missing)
                log.ticks.append({"frame_index": frame_index, "controller": controller,
                                  "tick": tick, "rel_tick": tick - epoch_tick,
                                  "request_id": record.get("source_request_id"), "action_index": record.get("action_index"),
                                  "hold": record.get("hold", False), "crossfade": record.get("crossfade", False),
                                  "limited": record.get("limited", False),
                                  "proposed_motor_deg": [round(v, 3) for v in record.get("proposed_motor_deg", [])],
                                  "sent_motor_deg": [round(float(v), 3) for v in sent_motor]})
                row = [
                    frame_index, wall, cycle - epoch, follower_time - epoch, send_time - epoch,
                    image_times["wrist"] - epoch, None if missing else overhead_time - epoch, int(not missing),
                    controller, tick, record.get("source_request_id"), record.get("action_index"),
                    int(bool(record.get("crossfade"))), record.get("limit_scale"),
                    *sent_motor.tolist(), *(feedback[j][0] for j in JOINTS), *(feedback[j][1] for j in JOINTS),
                    *(feedback[j][2] for j in JOINTS), *(float(v) for v in action_motor),
                ]
                stage = "recording_queue"
                writer.submit(observation | images, applied, row)
                frame_index += 1
                sleep(max(0.0, PERIOD - (perf_counter() - cycle)))
            if stop_key == "q" and not self.dry_run and mode in ("to_human", "human", "to_model"):
                # Q while the hand guides: lock the arm where it is before the powered return.
                stage = "lock_after_q"
                last_sent = self._lock(follower, guide, jaws, direction, lower, upper)
                if last_sent is None:
                    stop_key = ESCAPE
            keep_powered = stop_key == "q" and last_sent is not None
            log.event("stop", frame_index, key="q" if stop_key == "q" else "esc")
        except BaseException as exc:
            exc.recording_context = {"stage": stage, "frame_index": frame_index, "detected_unix_ns": time_ns()}
            # Not an emergency (camera, recording, feedback, code error): stop the arm where it is, powered, and let
            # record_session bring it home under torque (rf.return_after_error) instead of dropping it.
            hold = None if self.dry_run else last_sent
            if isinstance(exc, Exception) and hold is not None and mode in ("to_human", "human", "to_model"):
                try:
                    hold = self._lock(follower, guide, jaws, direction, lower, upper)   # None after Esc
                except Exception:
                    guide.off()   # stiff position control on the last command (the arm sags its 2-4 deg)
            keep_powered = rf.keep_for_return(exc, hold, origin)
            raise
        finally:
            log.add_requests(executor, epoch_tick)
            if not self.dry_run:
                guide.off()   # returns, retries and the next take use the normal position control
            if not keep_powered and not self.dry_run:
                try:
                    power.disable()
                except BaseException as exc:
                    exc.recording_context = {"stage": "disable_follower", "frame_index": frame_index,
                                             "detected_unix_ns": time_ns()}
                    raise
        return rf.Take(frame_index, missing_frames, origin, stop_key, last_sent if keep_powered else None)

    def after_save(self, root, episode_index, take):
        log = self.episode
        if log is None:
            return
        if self.dry_run:
            outcome = "dry_run"
        else:
            outcome = None
            while outcome is None:
                with KEYS.paused():
                    text = input("本条结果：输入 1 成功、0 失败、X 作废后回车\n").strip().lower()
                outcome = OUTCOMES.get(text)
                if outcome is None:
                    print("只认 1、0、X。", flush=True)
        summary = log.summary()
        line = {"episode_index": episode_index, "outcome": outcome, "started": log.started,
                "saved": datetime.now().astimezone().isoformat(timespec="seconds"),
                "interventions": [e for e in log.events if e["event"] in ("takeover", "handback_request", "handback")],
                "server": {k: self.link.metadata.get(k) for k in ("action_horizon", "checkpoint", "b601_rtc",
                                                                  "image_prep")},
                "executor": {"horizon": self.config.horizon, "execute_ticks": self.config.execute_ticks,
                             "crossfade_ticks": self.config.crossfade_ticks, "rtc": self.config.rtc},
                **summary}
        with (root / "rollout-episodes.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
        (root / f"rollout-episode-{episode_index:06d}.json").write_text(json.dumps(
            {"summary": line, "events": log.events, "errors": log.errors, "requests": log.requests, "ticks": log.ticks},
            ensure_ascii=False, default=str), encoding="utf-8")
        seam = summary["seam_vs_command_deg_median"]
        print(f"本条记为「{ {'success': '成功', 'failure': '失败', 'invalid': '作废', 'dry_run': '空跑'}[outcome] }」："
              f"模型 {summary['controller_frames']['model']} 帧、保持 {summary['controller_frames']['hold']} 帧、"
              f"人工 {summary['controller_frames']['human']} 帧，接管 {summary['takeovers']} 次；"
              f"换块接缝中位 {seam if seam is None else round(seam, 2)}°，回包延迟中位 "
              f"{summary['reply_age_ticks_median']} 拍，限速拍占 "
              f"{'—' if summary['limited_fraction'] is None else f'{summary['limited_fraction']:.1%}'}。", flush=True)


# ------------------------------------------------------------------------------------------ latency at start-up
def made_up_picture(seed):
    """A picture of this PC's camera size whose JPEG is about as big as a real one's (4-6 KB): a blank one would make
    the network look faster than it is."""
    camera, rng = current_rig().cameras.common, np.random.default_rng(seed)
    blocks = rng.integers(40, 216, (camera.height // 80 + 1, camera.width // 80 + 1, 3)).repeat(80, 0).repeat(80, 1)
    noise = rng.integers(-16, 17, (camera.height, camera.width, 3))
    return np.clip(blocks[:camera.height, :camera.width] + noise, 0, 255).astype(np.uint8)


def server_ms(timing):
    """The server's own time for one request (reply key server_timing.infer_ms), or None when it does not say."""
    value = (timing.get("server") or {}).get("infer_ms")
    return None if value is None else float(value)


def latency_check(link, config):
    """How long one chunk takes, before any arm or camera is opened: made-up pictures, otherwise the requests of a take
    (RTC included). It only tells: a slow or failed check never stops the program.

    The limit is half a chunk. A chunk that took L ticks to arrive has horizon - L rows left; the next one, asked for at
    the latest right then, needs L ticks again, so from horizon / 2 on the rows run out and the arm waits."""
    limit = config.horizon / 2 * PERIOD * 1000
    total, computing, travelling = [], [], []
    print("正在测推理延迟……", flush=True)
    try:
        pose = rf.load_start_pose()
        state = np.zeros(len(JOINTS)) if pose is None else np.array([pose[j] for j in JOINTS], float)
        images = {key: made_up_picture(seed) for seed, key in enumerate(CAMERA_KEYS.values())}
        executor = ChunkExecutor(config, RS_DIRECTIONS, [-1e6] * 7, [1e6] * 7, state)

        def ask(tick):
            context = executor.begin_request(tick)
            return link.submit(images, state, executor.wire_rtc(context)).result(timeout=INITIAL_TIMEOUT_S)

        executor.install_initial(ask(0)[0])      # not counted: the first request can be slower than all later ones
        for tick in range(1, LATENCY_REQUESTS + 1):
            _, timing = ask(tick)
            executor.cancel_request("latency_check")
            total.append(timing["client_total_ms"])
            if (inside := server_ms(timing)) is not None and timing.get("rpc_ms") is not None:
                computing.append(inside)
                travelling.append(max(0.0, timing["rpc_ms"] - inside))
    except Exception as exc:
        reason = f"有一次超过 {RPC_TIMEOUT_S:g} 秒没有回来，网络或者服务器很慢" if isinstance(exc, TimeoutError) else exc
        print(f"注意：推理延迟没测出来（{reason}）。不拦着，照常往下。", flush=True)
        return None
    median, slowest = float(np.median(total)), max(total)
    parts = (f"，其中服务器算 {np.median(computing):.0f} 毫秒、路上 {np.median(travelling):.0f} 毫秒" if computing else "")
    measured = f"测了 {len(total)} 次，中位 {median:.0f} 毫秒，最慢 {slowest:.0f} 毫秒{parts}"
    if slowest <= limit:
        print(f"推理延迟：{measured}。够快（超过 {limit:.0f} 毫秒，从臂才会停下来等动作）。", flush=True)
    else:
        print(f"注意，推理偏慢：{measured}。超过 {limit:.0f} 毫秒时新动作接不上，从臂会{'走一段停一下' if median > limit else '偶尔停一下'}。"
              "不拦着，照常往下；想快一点，先查网络，再看跑模型的那台机器是不是被别的程序占着。", flush=True)
    return {"median_ms": median, "slowest_ms": slowest, "limit_ms": limit}


# ------------------------------------------------------------------------------------------ no-robot check
def pipeline_test(link, seconds, executor_config):
    """Cameras + server + executor for `seconds`, the saved start pose as a constant state; prints statistics."""
    from rebot_capture import connect_cameras
    pose = rf.load_start_pose()
    state = np.array([pose[j] for j in JOINTS], float)
    executor = ChunkExecutor(executor_config, RS_DIRECTIONS, [-1e6] * 7, [1e6] * 7, state)
    log = EpisodeLog()
    with connect_cameras() as cameras:
        images, _ = rf.camera_frames(cameras)
        context = executor.begin_request(0)
        started = perf_counter()
        actions, timing = link.submit(policy_images(images), state, executor.wire_rtc(context)).result(INITIAL_TIMEOUT_S)
        print(f"第一段动作 {actions.shape}，耗时 {(perf_counter() - started) * 1000:.0f} ms", flush=True)
        executor.install_initial(actions)
        epoch, future, frame = perf_counter(), None, 0
        while perf_counter() - epoch < seconds:
            cycle = perf_counter()
            tick = elapsed_tick(cycle, epoch, FPS)
            images, _ = rf.camera_frames(cameras)
            if future is not None and future.done():
                try:
                    actions, timing = future.result()
                    executor.receive(tick, actions)
                    executor.requests[-1]["timing_ms"] = {k: round(v, 1) for k, v in timing.items()
                                                          if k.endswith("_ms") and v is not None}
                except Exception as exc:
                    executor.cancel_request(f"error: {exc}")
                    log.errors.append({"frame_index": frame, "error": str(exc)})
                future = None
            if future is None and executor.should_request(tick):
                context = executor.begin_request(tick)
                future = link.submit(policy_images(images), state, executor.wire_rtc(context))
            _, record = executor.step(tick)
            controller = "hold" if record["hold"] else "model"
            log.controller_counts[controller] += 1
            log.ticks.append({"controller": controller, "hold": record["hold"], "limited": record["limited"]})
            frame += 1
            sleep(max(0.0, PERIOD - (perf_counter() - cycle)))
        log.add_requests(executor, 0)
    summary = log.summary()
    rpc = [r["timing_ms"].get("rpc_ms") for r in log.requests if r.get("timing_ms")]
    print(json.dumps({**summary, "rpc_ms_median": float(np.median(rpc)) if rpc else None,
                      "rpc_ms_p95": float(np.percentile(rpc, 95)) if rpc else None,
                      "errors_sample": log.errors[:3]}, ensure_ascii=False, indent=1), flush=True)
    return summary


# ------------------------------------------------------------------------------------------ main
def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="never enable the follower; log the commands")
    parser.add_argument("--no-robot", action="store_true", help="cameras + policy only, for SECONDS (default 20)")
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("--no-rtc", action="store_true", help="plain sampling even if the server offers RTC")
    executor = rf.TASK.executor_config()   # task.yaml inference.executor; the horizon comes from the server
    parser.add_argument("--execute-ticks", type=int, default=executor.execute_ticks)
    parser.add_argument("--crossfade-ticks", type=int, default=executor.crossfade_ticks)
    parser.add_argument("--port", type=int, default=LOCAL_PORT, help="local tunnel port")
    parser.add_argument("--no-tunnel", action="store_true", help="the tunnel is set up elsewhere")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("lerobot_robot_seeed_b601.seeed_b601_rs_follower").setLevel(logging.ERROR)
    try:
        if not args.no_robot and not sys.stdin.isatty():
            raise RuntimeError("请在本机终端运行或从网页「现场采集」启动，以便随时按 Esc 停止。")
        if not args.no_robot:
            watch_web_parent("rollout")   # started from the 现场采集 page: wind down safely if the page goes away
        print("B601-RS  |  模型推理采集（你自己的推理服务 + 动作块执行器，可拖动接管）" + ("  【空跑】" if args.dry_run else ""))
        print(f"任务：{rf.TASK.title}（{rf.TASK.name}）  录像目录：{rf.TASK.recordings_dir}")
        tunnel = Tunnel(local=args.port) if not args.no_tunnel else None
        if tunnel is not None:
            tunnel.__enter__()
        link = None
        try:
            link = PolicyLink(port=args.port, tunnel=tunnel)
            config = rf.TASK.executor_config(horizon=link.horizon,
                                             execute_ticks=min(args.execute_ticks, link.horizon),
                                             crossfade_ticks=args.crossfade_ticks,
                                             rtc=link.rtc and executor.rtc and not args.no_rtc)
            print(f"推理服务已连接：动作块 {link.horizon} 步，RTC {'开' if config.rtc else '关'}，"
                  f"每块执行约 {config.execute_ticks} 拍，过渡 {config.crossfade_ticks} 拍。", flush=True)
            latency_check(link, config)
            if args.no_robot:
                pipeline_test(link, args.seconds, config)
                return 0
            print("请关闭其他机械臂控制程序，清空从臂活动范围，人站在急停旁。", flush=True)
            task = rf.ask_task()
            if task is None:
                return 0
            if args.dry_run:
                task = DRY_RUN_TASK
                print(f"空跑：本批任务描述记为「{task}」，不会混进训练数据。", flush=True)
            rollout = Rollout(link, dry_run=args.dry_run, executor_config=config)
            from rebot_capture import connect_cameras
            # Gravity model loaded for hand-guided takeover; HandGuide keeps it off outside a takeover.
            # Both cameras are required: the policy needs them, and one that is missing now does not come back later.
            with rf.connect_follower_disabled(gravity=True) as power, connect_cameras() as cameras:
                rollout.guide = HandGuide(power.follower)
                rf.record_session(None, power, cameras, task, take_fn=rollout.take, header=ROLLOUT_COLUMNS,
                                  ready_prompt=DRY_READY_PROMPT if args.dry_run else READY_PROMPT,
                                  after_save=rollout.after_save, never_power=args.dry_run)
            return 0
        finally:
            if link is not None:
                link.close()
            if tunnel is not None:
                tunnel.__exit__(None, None, None)
    except (KeyboardInterrupt, EOFError):
        return 0
    except Exception as exc:
        print(f"采集已退出：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
