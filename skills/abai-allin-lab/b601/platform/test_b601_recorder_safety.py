"""Offline tests: a recorder winds down when its capture page is gone, the SSH tunnel comes back, the PCAN hint,
no disable on connecting until the arm rests or is held, no black overhead picture for the policy, no move by itself
after an error during a take, a dry run that never powers the arm.

    python -X utf8 -m unittest test_b601_recorder_safety -v

No arm, no camera, no server: a stand-in recorder runs in a hidden console window, a stand-in "ssh" is a small
Python listener, and the Seeed plugin talks to a stand-in CAN controller that writes down every command.
"""

import os
from pathlib import Path

import b601_testenv  # noqa: F401  (first: sample rig, task and calibration instead of this PC's)

from concurrent.futures import Future
from contextlib import contextmanager
import importlib.util
import math
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

import numpy as np

import b601_parent_watch as pw
from b601_web_console import collector_state

HERE = Path(__file__).resolve().parent
NEEDS_PLUGIN = unittest.skipUnless(os.name == "nt" and importlib.util.find_spec("lerobot_robot_seeed_b601"),
                                   "needs the Seeed plugin on Windows")

# A rollout recorder in miniature: a take, the result prompt, the ready prompt (same console markers and the same
# key reading as b601_rollout.py).
FAKE_RECORDER = r'''
import sys, time
sys.path.insert(0, {platform!r})
from b601_keys import KEYS
from b601_parent_watch import watch_web_parent
watch_web_parent("rollout")
log = open({log!r}, "a", encoding="utf-8")
print("推理中：模型控制。H 接管，Q 结束本条，Esc 急停。", flush=True)
while "q" not in KEYS.take():
    time.sleep(0.05)
log.write("take:q\n"); log.flush()
print("保持上力回起始位……", flush=True); time.sleep(1.0)
with KEYS.paused():
    text = input("本条结果：输入 1 成功、0 失败、X 作废后回车\n").strip().lower()
log.write("result:" + text + "\n"); log.flush()
with KEYS.paused():
    text = input("摆好零件，按 Enter 开始一条（模型控制，人站在急停旁）；输入 Q 后回车结束。\n").strip().lower()
log.write("ready:" + text + "\n"); log.close()
'''


def hidden_console():
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0   # SW_HIDE: its own console, not shown
    return {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": info}


class WindDown(unittest.TestCase):
    def test_keys_for_each_state(self):
        cases = {
            "摆好零件，按 Enter 开始一条；输入 Q 后回车结束。": ("q", True),
            "任务描述（直接回车使用标准描述，输入 Q 退出）：": ("q", True),
            "拖动模式：握住小臂拖动从臂，按 Q 保存": ("q", False),
            "正在采集。按 Q 结束": ("q", False),
            "推理中：模型控制": ("q", False),
            "人工接管中：手扶从臂": ("q", False),
            "本条结果：输入 1 成功、0 失败、X 作废后回车": ("x", True),
            "保持上力回起始位……": None,
            "回位暂停：从臂上力停在原地。Enter 重试回位，Esc 断力": None,   # never Esc from the watch
            "正在校准相机亮度": None,
            "采集已退出：连不上": None,
        }
        for screen, expected in cases.items():
            state, _, keys = collector_state("rollout", [screen])
            self.assertEqual(pw.next_key(state, keys), expected, screen)
            self.assertNotEqual((pw.next_key(state, keys) or ("",))[0], "esc")

    def test_parent_spec(self):
        self.assertEqual(pw.parent_spec("123:456"), (123, 456))
        self.assertIsNone(pw.parent_spec("nonsense"))
        self.assertIsNone(pw.parent_spec(""))
        pid, created = pw.parent_spec(pw.spec_for(os.getpid()))
        self.assertTrue(pw.alive(pid, created))
        self.assertFalse(pw.alive(pid, created - 60_000))   # same pid, other process (reused pid)

    def test_not_started_by_hand(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("B601_WEB_PARENT", None)
            self.assertFalse(pw.watch_web_parent("teach"))

    @unittest.skipUnless(os.name == "nt", "Windows consoles")
    def test_recorder_ends_itself_when_the_page_is_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log.txt"
            script = Path(tmp) / "fake_recorder.py"
            script.write_text(FAKE_RECORDER.format(platform=str(HERE), log=str(log)), encoding="utf-8")
            page = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
            env = dict(os.environ, PYTHONUTF8="1", B601_WEB_PARENT=pw.spec_for(page.pid))
            recorder = subprocess.Popen([sys.executable, "-u", str(script)], env=env, cwd=tmp, **hidden_console())
            try:
                time.sleep(4)
                self.assertIsNone(recorder.poll(), "the recorder must keep running while its page runs")
                self.assertFalse(log.exists() and log.read_text(encoding="utf-8"))
                page.kill()          # the capture page's window is closed
                recorder.wait(40)
            finally:
                page.kill()
                if recorder.poll() is None:
                    recorder.kill()
            self.assertEqual(log.read_text(encoding="utf-8").split(), ["take:q", "result:x", "ready:q"])


class TunnelComesBack(unittest.TestCase):
    """b601_rollout.Tunnel with a stand-in ssh: a Python process listening on the local port."""

    @staticmethod
    def free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    def test_rebuild_and_outside_tunnel(self):
        import b601_rollout as ro
        port = self.free_port()
        started = []
        real_popen = subprocess.Popen

        def fake_ssh(args, **kwargs):
            listener = ("import socket,time; s=socket.socket(); s.bind(('127.0.0.1',%d)); s.listen(); "
                        "time.sleep(120)" % port)
            started.append(args)
            return real_popen([sys.executable, "-c", listener], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        tunnel = ro.Tunnel(host="gpu-server", local=port, remote=8001)
        with mock.patch.object(ro.subprocess, "Popen", side_effect=fake_ssh):
            try:
                self.assertTrue(tunnel.ensure())               # first start
                self.assertFalse(tunnel.ensure())              # up: nothing to do
                for option in ("ServerAliveInterval=10", "ServerAliveCountMax=3", "ExitOnForwardFailure=yes"):
                    self.assertIn(option, started[0])
                self.assertIn(f"{port}:127.0.0.1:8001", started[0])
                tunnel.proc.kill()                             # the connection drops
                tunnel.proc.wait(5)
                time.sleep(0.3)
                self.assertTrue(tunnel.ensure())               # rebuilt
                self.assertEqual((tunnel.restarts, len(started)), (1, 2))
            finally:
                tunnel.__exit__(None, None, None)
                tunnel.proc.wait(5)
        # Someone else's tunnel on the port is used as it is (another port: the old one may sit in TIME_WAIT).
        with socket.socket() as outside:
            outside.bind(("127.0.0.1", 0))
            outside.listen()
            other = ro.Tunnel(host="gpu-server", local=outside.getsockname()[1], remote=8001)
            with mock.patch.object(ro.subprocess, "Popen", side_effect=AssertionError("no ssh expected")):
                self.assertFalse(other.ensure())
        # No server configured and nothing listening: a clear error.
        with self.assertRaises(RuntimeError):
            ro.Tunnel(host=None, local=self.free_port(), remote=8001).ensure()


class CanBusy(unittest.TestCase):
    def test_hint(self):
        import rebot_follow as rf
        error = RuntimeError("PCAN initialize failed: PCAN status=0x04000000 (PCAN_ERROR_INITIALIZE)")
        with mock.patch.object(rf, "other_recorders", lambda: ["PID 42 b601_rollout.py（D:/x）"]):
            hint = rf.can_busy_hint(error)
        self.assertIn("可能有另一个采集程序还占着 CAN", str(hint))
        self.assertIn("PID 42 b601_rollout.py", str(hint))
        self.assertIn("也不要在任务管理器里结束它", str(hint))   # a killed recorder can leave the arm powered
        self.assertIsNone(rf.can_busy_hint(RuntimeError("未找到从臂完整的标定文件")))
        self.assertIsInstance(rf.other_recorders(), list)


class FakeMotor:
    """A RobStride motor on paper: it goes where an enabled MIT command sends it, and every call is written down."""

    def __init__(self, name, log, degrees, silent=False):
        self.name, self.log, self.pos, self.silent, self.on = name, log, math.radians(degrees), silent, False

    def _write(self, what):
        self.log.append((self.name, what))

    def enable(self):
        self._write("enable")
        self.on = True

    def disable(self):
        self._write("disable")
        if self.silent:
            raise RuntimeError("no reply")
        self.on = False

    def send_mit(self, pos, vel, kp, kd, tau):
        self._write("mit")
        if self.on and kp > 0:
            self.pos = pos

    def robstride_get_param_f32_host_id(self, param, host, timeout):
        if self.silent:
            raise RuntimeError("no reply")
        return self.pos

    def robstride_get_param_i8(self, param, timeout):
        return 0

    def get_state(self):
        return types.SimpleNamespace(pos=self.pos, vel=0.0, torq=0.0, t_mos=30.0, status_code=0, arbitration_id=0)

    def request_feedback(self):
        pass

    def close(self):
        pass


def fake_bus(log, pose, silent=()):
    """Stands in for motorbridge.Controller under the real Seeed plugin."""
    names = iter(pose)

    class Bus:
        def __init__(self, channel):
            self.motors = []

        def add_robstride_motor(self, can_id, host_id, model):
            name = next(names)
            self.motors.append(FakeMotor(name, log, pose[name], name in silent))
            return self.motors[-1]

        def enable_all(self):
            for motor in self.motors:
                motor.enable()

        def poll_feedback_once(self):
            pass

        def close(self):
            log.append(("bus", "close"))
    return Bus


def commands(log):
    return [what for _, what in log if what in ("enable", "disable", "mit")]


@NEEDS_PLUGIN
class ReleaseOnConnect(unittest.TestCase):
    """The first disable of a session drops an arm that a killed recorder left hanging under power."""

    def connect(self, pose_change=None, answer=None, silent=(), tty=True, **options):
        import rebot_follow as rf
        pose = dict(rf.load_start_pose(), **(pose_change or {}))
        log, asked = [], []

        def person(prompt=""):
            asked.append(prompt)
            log.append(("person", "asked"))
            return answer
        with mock.patch("lerobot_robot_seeed_b601.seeed_b601_follower.MotorBridgeController", fake_bus(log, pose, silent)), \
                mock.patch("builtins.input", person), mock.patch.object(rf.sys, "stdin", mock.Mock(isatty=lambda: tty)), \
                mock.patch("builtins.print"):
            try:
                with rf.connect_follower_disabled(**options) as power:
                    log.append(("program", "connected"))
                    rf.read_follower(power.follower)
                return log, asked, None
            except Exception as exc:
                return log, asked, exc

    def test_resting_arm_is_disabled_without_a_question(self):
        log, asked, error = self.connect({"gripper": 60.0, "wrist_yaw": 8.0})
        self.assertIsNone(error)
        self.assertEqual((asked, commands(log)), ([], ["disable"] * 7))

    def test_raised_arm_is_only_disabled_after_a_person_holds_it(self):
        log, asked, error = self.connect({"shoulder_lift": 60.0}, answer="")
        self.assertIsNone(error)
        self.assertIn("扶稳后按 Enter 断力", asked[0])
        self.assertEqual(collector_state("teach", asked[0].splitlines())[0], "prompt")
        self.assertLess(log.index(("person", "asked")), log.index(("shoulder_pan", "disable")))
        self.assertEqual(commands(log), ["disable"] * 7)

    def test_declined_or_unattended_leaves_the_arm_alone(self):
        for options in ({"answer": "q"}, {"tty": False}):
            log, _, error = self.connect({"shoulder_lift": 60.0}, **options)
            self.assertIsInstance(error, RuntimeError)
            self.assertEqual(commands(log), [], options)
            self.assertEqual(log[-1], ("bus", "close"))

    def test_read_only_sends_nothing_even_to_a_raised_arm(self):
        log, asked, error = self.connect({"shoulder_lift": 60.0}, read_only=True)
        self.assertIsNone(error)
        self.assertEqual((asked, commands(log)), ([], []))

    def test_no_reply(self):
        import rebot_follow as rf
        log, _, error = self.connect(silent=rf.JOINTS)
        self.assertIsInstance(error, rf.FollowerSilent)
        self.assertEqual(commands(log), [])
        log, _, error = self.connect(silent=("elbow_flex",))
        self.assertIn("J3 没有回包", str(error))
        self.assertEqual(commands(log), [])


@NEEDS_PLUGIN
class ErrorDuringATake(unittest.TestCase):
    """The operator's hand may be on the arm when a take stops on an error: it stands still until Enter."""

    def run_error(self, key, after_s=0.6):
        """A take that fails with the arm 6 deg away from its start pose. Returns what the arm did before and after
        `key`, the screen and the sounds."""
        import rebot_follow as rf
        reference, log, screen, sounds = rf.load_start_pose(), [], [], []

        class Keys:
            def __init__(self):
                self.started, self.pressed_at = None, None

            def take(self):
                if not any("回位暂停" in line for line in screen) or self.pressed_at is not None:
                    return []
                self.started = self.started or time.perf_counter()
                if time.perf_counter() - self.started < after_s:
                    return []
                self.pressed_at = len(log)
                return [key]

            paused = rf.KEYS.paused
        keys = Keys()
        with mock.patch("lerobot_robot_seeed_b601.seeed_b601_follower.MotorBridgeController", fake_bus(log, reference)), \
                mock.patch("builtins.print", lambda *a, **k: screen.append(str(a[0]) if a else "")), \
                mock.patch.object(rf, "alert_sound", lambda: sounds.append(len(log))), \
                mock.patch.object(rf, "KEYS", keys), tempfile.TemporaryDirectory() as tmp:
            with rf.connect_follower_disabled() as power:
                follower = power.follower
                home = rf.checked_start_origin(reference, follower.config.joint_limits)
                power.enable()
                held = dict(home, shoulder_pan=home["shoulder_pan"] + 6.0)
                follower.send_action({f"{j}.pos": held[j] / follower.config.joint_directions[j] for j in rf.JOINTS})
                del log[:]
                error = RuntimeError("从臂 J3 未读到有效反馈")
                self.assertTrue(rf.keep_for_return(error, held, home))
                pan = follower.motors["shoulder_pan"]
                moved = []
                send = pan.send_mit

                def watch(pos, *rest):
                    moved.append((keys.pressed_at is not None, round(math.degrees(pos) - held["shoulder_pan"], 2)))
                    send(pos, *rest)
                pan.send_mit = watch
                rf.return_after_error(power, error, home, Path(tmp) / "telemetry-episode-000000.csv")
                released = not power.needs_disable
                away = math.degrees(pan.pos) - home["shoulder_pan"]
        return types.SimpleNamespace(moved=moved, log=log, pressed_at=keys.pressed_at, screen=screen, sounds=sounds,
                                     released=released, away=away)

    def test_stands_still_until_enter_then_goes_home(self):
        run = self.run_error("\r")
        before = [offset for pressed, offset in run.moved if not pressed]
        self.assertGreater(len(before), 5)                          # held for as long as nobody pressed a key
        self.assertEqual(set(before), {0.0})
        self.assertNotIn("disable", commands(run.log[:run.pressed_at]))
        self.assertEqual(len(run.sounds), 1)
        self.assertLess(abs(run.away), 1.0)                         # Enter: home, and only there released
        self.assertTrue(run.released)
        pause = next(line for line in run.screen if "回位暂停" in line)
        self.assertIn("采集中出错：从臂 J3 未读到有效反馈", pause)
        state, _, keys = collector_state("teach", [pause])
        self.assertEqual((state, keys), ("episode", {"enter", "esc"}))
        self.assertIsNone(pw.next_key(state, keys))                 # page closed meanwhile: still waits for a person

    def test_esc_releases_it_on_the_spot(self):
        run = self.run_error("\x1b")
        self.assertEqual({offset for _, offset in run.moved}, {0.0})
        self.assertTrue(run.released)
        self.assertEqual(commands(run.log)[-7:], ["disable"] * 7)


class FakeCamera:
    height, width = 48, 64

    def __init__(self, shade):
        self.frame_lock, self.image, self.lost = threading.Lock(), np.full((48, 64, 3), shade, np.uint8), False

    latest_frame = property(lambda self: self.image)
    latest_timestamp = property(lambda self: time.perf_counter() - (5.0 if self.lost else 0.0))


class FakeLink:
    """The policy server: every chunk asks J1 to move on by 0.5 deg per row. Keeps the pictures it was given."""
    horizon, rtc, metadata = 50, False, {}

    def __init__(self):
        self.seen = []

    def refresh(self):
        pass

    def submit(self, images, state, rtc=None):
        self.seen.append(int(images["observation.images.overhead"].max()))
        rows = np.tile(np.asarray(state, float), (50, 1))
        rows[:, 0] += 0.5 * np.arange(50)
        future = Future()
        future.set_result((rows / np.array([1, 1, -1, -1, -1, 1, 6.0]), {"client_total_ms": 1.0}))
        return future


@NEEDS_PLUGIN
class OverheadLost(unittest.TestCase):
    """The overhead camera stops during inference: no black picture for the policy, the arm holds and waits."""

    def setUp(self):
        self.pressed = set()

    def press(self, t, keys):
        """Each key once, at the first tick after its second."""
        due = next((at for at in keys if at <= t and at not in self.pressed), None)
        self.pressed.add(due)
        return keys.get(due)

    def run_take(self, script, lost_at_start=False):
        """script(second, cameras, j1) -> key or None, once per control tick."""
        import b601_rollout as ro
        import rebot_follow as rf
        reference = rf.load_start_pose()
        log, rows, screen = [], [], []
        cameras, link = {"wrist": FakeCamera(90), "overhead": FakeCamera(120)}, FakeLink()
        cameras["overhead"].lost = lost_at_start

        class Keys:
            def __init__(self):
                self.started = None

            def take(self):
                if not link.seen:          # before the first chunk
                    return []
                self.started = self.started or time.perf_counter()
                key = script(time.perf_counter() - self.started, cameras, rows)
                return [key] if key else []

            paused = rf.KEYS.paused
        writer = mock.Mock(submit=lambda observation, action, row: rows.append(dict(zip(ro.ROLLOUT_COLUMNS, row))))
        with mock.patch("lerobot_robot_seeed_b601.seeed_b601_follower.MotorBridgeController", fake_bus(log, reference)), \
                mock.patch("builtins.print", lambda *a, **k: screen.append(str(a[0]) if a else "")), \
                mock.patch.object(ro, "alert_sound"), mock.patch.object(ro, "KEYS", Keys()):
            with rf.connect_follower_disabled(gravity=True) as power:
                rollout = ro.Rollout(link)
                del log[:]
                take = error = None
                try:
                    take = rollout.take(None, power, cameras, writer,
                                        rf.checked_start_origin(reference, power.follower.config.joint_limits))
                except rf.TakeNotStarted as exc:
                    error = exc
                enabled = [what for _, what in log if what in ("enable", "disable")]
        return types.SimpleNamespace(take=take, error=error, rows=rows, screen=screen, seen=link.seen, power=enabled,
                                     episode=rollout.episode)

    def test_holds_and_continues_only_after_enter(self):
        import b601_rollout as ro

        def script(t, cameras, rows):
            cameras["overhead"].lost = 0.6 <= t < 1.4
            return self.press(t, {2.0: "\r", 2.8: "q"})
        run = self.run_take(script)
        self.assertEqual(run.take.stop_key, "q")
        self.assertIsNotNone(run.take.last_sent)                       # still powered: Q returns under torque
        self.assertEqual(run.power, ["enable"] * 7)                    # never released during the take
        self.assertEqual(set(run.seen), {120})                         # the policy never saw a black picture
        j1 = [row["J1_sent_motor_deg"] for row in run.rows]
        first = next(i for i, row in enumerate(run.rows) if not row["overhead_valid"])
        resumed = next(i for i, row in enumerate(run.rows) if i > first and row["controller"] == "model")
        self.assertGreater(j1[first - 1] - j1[0], 2.0)                 # it was moving
        self.assertEqual(set(j1[first:resumed]), {j1[first - 1]})      # stands still, also once the picture is back
        self.assertTrue(any(row["overhead_valid"] for row in run.rows[first:resumed]))
        self.assertGreater(j1[-1] - j1[resumed], 2.0)                  # moves again after Enter
        events = [e["event"] for e in run.episode.events]
        self.assertEqual([e for e in events if e.startswith("overhead")], ["overhead_lost", "overhead_resumed"])
        self.assertEqual(run.episode.summary()["overhead_lost"], 1)
        self.assertEqual(run.screen.count(ro.NO_PICTURE_PROMPT), 1)
        self.assertEqual(run.screen.count(ro.PICTURE_BACK_PROMPT), 1)

    def test_enter_does_nothing_without_a_picture_and_q_still_ends(self):
        def script(t, cameras, rows):
            cameras["overhead"].lost = t >= 0.5
            return "q" if t >= 1.5 else "\r" if t >= 0.8 else None
        run = self.run_take(script)
        self.assertEqual((run.take.stop_key, set(run.seen)), ("q", {120}))
        self.assertEqual({row["controller"] for row in run.rows if not row["overhead_valid"]}, {"hold"})
        self.assertIsNotNone(run.take.last_sent)

    def test_hand_takeover_while_the_picture_is_gone(self):
        def script(t, cameras, rows):
            cameras["overhead"].lost = t >= 0.5
            return self.press(t, {0.8: "h", 2.6: "h", 4.0: "q"})
        run = self.run_take(script)
        order = [c for i, c in enumerate(row["controller"] for row in run.rows)
                 if i == 0 or c != run.rows[i - 1]["controller"]]
        self.assertEqual(order, ["model", "hold", "human", "hold"])    # handing back without a picture waits, too
        self.assertEqual(set(run.seen), {120})
        self.assertEqual(run.power, ["enable"] * 7)

    def test_no_take_without_the_picture(self):
        run = self.run_take(lambda t, cameras, rows: None, lost_at_start=True)
        self.assertIn("俯视相机没有画面", str(run.error))
        self.assertEqual((run.seen, run.power, run.rows), ([], [], []))

    def test_page_keys(self):
        import b601_rollout as ro
        for prompt, keys in ((ro.NO_PICTURE_PROMPT, {"q", "esc", "h"}), (ro.PICTURE_BACK_PROMPT, {"q", "esc", "h", "enter"})):
            state, _, offered = collector_state("rollout", ["推理中：模型控制从臂。", prompt])
            self.assertEqual((state, offered), ("episode", keys))
            self.assertEqual(pw.next_key(state, offered), ("q", False))   # page gone: back to the start pose under power


@NEEDS_PLUGIN
class DryRun(unittest.TestCase):
    """空跑 (b601_rollout.py --dry-run), the whole program: the arm never gets torque, also not after Q with the arm
    off its start pose (the check after saving must not drive it home under power)."""

    def run_main(self, *argv, script, lost=(9.0, 9.0)):
        """Two takes with the keys of `script` (second -> key) in each. After the first one a hand leaves the arm 6 deg
        away. The person answers every question with Enter and lays the arm back when the screen asks for it."""
        import b601_rollout as ro
        import rebot_follow as rf
        reference = rf.load_start_pose()
        log, screen, asked, motors, takes = [], [], [], [], []
        cameras, link = {"wrist": FakeCamera(90), "overhead": FakeCamera(120)}, FakeLink()
        link.close = lambda: None

        class Bus(fake_bus(log, reference)):
            def __init__(self, channel):
                super().__init__(channel)
                motors.append(self.motors)

        class Keys:
            paused = rf.KEYS.paused

            def new_take(self):
                self.chunks, self.started, self.left = len(link.seen), None, dict(script)

            def take(self):
                if len(link.seen) == self.chunks:     # before the first chunk of this take
                    return []
                self.started = self.started or time.perf_counter()
                t = time.perf_counter() - self.started
                cameras["overhead"].lost = lost[0] <= t < lost[1]
                due = [at for at in self.left if at <= t]
                return [self.left.pop(at) for at in due]
        keys = Keys()
        keys.new_take()
        real_take = ro.Rollout.take

        def take(rollout, *args):
            keys.new_take()
            takes.append(real_take(rollout, *args))
            if len(takes) == 1:
                motors[0][0].pos += math.radians(6.0)
            return takes[-1]

        def person(prompt=""):
            asked.append(prompt or screen[-1])
            if "本条结果" in asked[-1]:
                return "x"
            if "复查起始姿态" in asked[-1]:
                motors[0][0].pos = math.radians(reference["shoulder_pan"])
            return "q" if len(takes) == 2 else ""

        @contextmanager
        def ready(value):
            yield value

        def dataset(root, *_):
            root.mkdir(parents=True, exist_ok=True)
            return types.SimpleNamespace(num_episodes=len(takes), save_episode=lambda: None, finalize=lambda: None)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("lerobot_robot_seeed_b601.seeed_b601_follower.MotorBridgeController", Bus), \
                mock.patch("builtins.print", lambda *a, **k: screen.append(str(a[0]) if a else "")), \
                mock.patch("builtins.input", person), mock.patch("rebot_capture.connect_cameras", lambda: ready(cameras)), \
                mock.patch.object(type(rf.TASK), "recordings_dir", Path(tmp)), \
                mock.patch.multiple(rf, KEYS=keys, open_dataset=dataset, EpisodeWriter=lambda *a, **k: ready(mock.Mock()),
                                    check_brightness=lambda *_: {}, record_brightness=lambda *_: None), \
                mock.patch.multiple(ro, KEYS=keys, PolicyLink=lambda **_: link, alert_sound=lambda: None,
                                    watch_web_parent=lambda *_: None), \
                mock.patch.object(ro.Rollout, "take", take), \
                mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: True)), \
                mock.patch.object(sys, "argv", ["b601_rollout.py", "--no-tunnel", *argv]):
            code = ro.main()
        self.assertEqual((code, len(takes)), (0, 2), "\n".join(screen))
        return types.SimpleNamespace(commands=set(commands(log)), screen=screen, asked=asked)

    def test_never_powered_and_a_person_lays_it_back(self):
        run = self.run_main("--dry-run", script={0.4: "q"})
        self.assertEqual(run.commands, {"disable"})
        self.assertEqual(sum("复查起始姿态" in question for question in run.asked), 1)

    def test_the_screen_never_says_the_arm_holds_itself(self):
        """Somebody who lifted the arm in a pretended takeover lets go when the screen says it is locked."""
        run = self.run_main("--dry-run", script={0.8: "h", 2.6: "h", 3.4: "q"}, lost=(0.2, 0.5))
        self.assertEqual(run.commands, {"disable"})
        for word in ("带力", "锁定", "变轻", "从臂保持，", "自动回位"):
            self.assertEqual([line for line in run.screen if word in line], [], word)
        for marker in ("推理中：", "俯视相机没有画面：", "俯视相机有画面了：", "人工接管中：", "交回模型："):
            self.assertTrue(any(marker in line for line in run.screen), marker)   # what the capture page reads

    def test_a_real_take_is_powered_and_goes_home(self):
        run = self.run_main(script={0.4: "q"})
        self.assertEqual(run.commands, {"enable", "mit", "disable"})   # the stand-ins do see it
        self.assertEqual(sum("复查起始姿态" in question for question in run.asked), 0)

    def test_page_keys(self):
        import b601_rollout as ro
        for prompt, expected in ((ro.DRY_READY_PROMPT, ("prompt", {"enter", "q"})),
                                 (ro.DRY_NO_PICTURE_PROMPT, ("episode", {"q", "esc", "h"})),
                                 (ro.DRY_PICTURE_BACK_PROMPT, ("episode", {"q", "esc", "h", "enter"}))):
            state, _, offered = collector_state("rollout", [prompt])
            self.assertEqual((state, offered), expected)


if __name__ == "__main__":
    unittest.main()
