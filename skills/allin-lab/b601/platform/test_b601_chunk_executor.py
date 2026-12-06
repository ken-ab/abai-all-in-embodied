"""Offline tests for b601_chunk_executor and b601_policy_client, against small policy servers on this PC.

    python -X utf8 -m unittest test_b601_chunk_executor -v
"""
from contextlib import redirect_stdout
import io
from pathlib import Path
import shutil
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

import b601_testenv  # noqa: F401  (first: sample rig, task and calibration instead of this PC's)

import b601_chunk_executor as ex
import b601_policy_client as client
import b601_task

CROP_TASK = str(Path(__file__).resolve().parent / "testdata" / "crop-task")   # a task whose policy saw cropped pictures

DIRECTION = np.array([1, 1, -1, -1, -1, 1, 6.0])
LOWER = np.array([-145, 0, 0, -80, -90, -130, 0.0])
UPPER = np.array([145, 170, 200, 90, 90, 130, 270.0])
START = np.array([0, 20, 20, 0, 0, 0, 10.0])


def make(config=None, command=START):
    return ex.ChunkExecutor(config or ex.ExecutorConfig(), DIRECTION, LOWER, UPPER, command)


def chunk_from(motor_rows):
    return np.asarray(motor_rows, float) / DIRECTION


def ramp_chunk(obs_tick, horizon, offset=0.0, speed=0.5):
    """Motor-space plan: J2 moves `speed` deg/tick from START (+ a per-chunk offset = the seam)."""
    rows = np.tile(START, (horizon, 1))
    rows[:, 1] += speed * (obs_tick + np.arange(horizon)) + offset
    return chunk_from(rows)


def run(config, latency, ticks=400, offset_fn=lambda rid: 0.0, speed=0.5, policy=None):
    """Closed-loop schedule test with a fake policy that answers after `latency` ticks."""
    e = make(config)
    e.begin_request(0)
    e.install_initial(ramp_chunk(0, config.horizon, offset_fn(0), speed))
    pending, records = None, []
    for tick in range(1, ticks):
        if pending is not None and tick >= pending[0]:
            e.receive(tick, pending[1])
            pending = None
        if e.should_request(tick):
            context = e.begin_request(tick)
            actions = (policy or (lambda c: ramp_chunk(c["observation_tick"], config.horizon,
                                                       offset_fn(c["request_id"]), speed)))(context)
            pending = (tick + latency(context["request_id"]), actions)
        records.append(e.step(tick)[1])
    return e, records


class Limiter(unittest.TestCase):
    def test_arm_step_keeps_direction_and_respects_every_joint(self):
        e = make()
        target = START + np.array([2.0, 8.0, 0, 0, 0, 0, 0])
        command, scale = e.limit(START, target)
        step = command - START
        self.assertAlmostEqual(scale, 0.5)                       # J2: 8 / 4.0 is the binding ratio
        np.testing.assert_allclose(step[:2], [1.0, 4.0])
        self.assertTrue((np.abs(step[:6]) <= np.asarray(ex.DEFAULT_ARM_STEP_DEG) + 1e-9).all())

    def test_ordinary_steps_pass_unchanged(self):
        e = make()
        target = START + np.array([0.5, 2.5, 1.0, 2.0, 0.5, 0.4, 9.0])
        command, scale = e.limit(START, target)
        self.assertEqual(scale, 1.0)
        np.testing.assert_allclose(command, target)

    def test_gripper_has_its_own_limit(self):
        e = make()
        command, scale = e.limit(START, START + np.array([0, 0, 0, 0, 0, 0, 60.0]))
        self.assertEqual(scale, 1.0)
        self.assertAlmostEqual(command[6] - START[6], ex.DEFAULT_GRIPPER_STEP_DEG)

    def test_joint_limits_still_apply(self):
        e = make()
        command, _ = e.limit(START, START + np.array([0, -30.0, 0, 0, 0, 0, 0]))
        self.assertGreaterEqual(command[1], LOWER[1])


class Crossfade(unittest.TestCase):
    def seam_commands(self, crossfade):
        e = make(ex.ExecutorConfig(crossfade_ticks=crossfade, rtc=False))
        e.begin_request(0)
        e.install_initial(chunk_from(np.tile(START, (50, 1))))
        for tick in range(1, 10):
            e.step(tick)
        e.begin_request(5)
        seam = np.tile(START, (50, 1))
        seam[:, 1] += 2.0                                         # the new plan disagrees by 2 deg on J2
        record = e.receive(10, chunk_from(seam))
        return record, np.array([e.step(t)[0][1] for t in range(10, 22)]) - START[1]

    def test_crossfade_spreads_a_two_degree_seam(self):
        record, j2 = self.seam_commands(8)
        self.assertAlmostEqual(record["seam_vs_old_plan_deg"], 2.0)
        steps = np.diff(np.r_[0.0, j2])
        self.assertLessEqual(steps.max(), 2.0 / 9 + 1e-9)        # 8-tick linear fade, never a jump
        self.assertAlmostEqual(j2[-1], 2.0)

    def test_hard_switch_jumps_in_one_tick(self):
        _, j2 = self.seam_commands(0)
        self.assertAlmostEqual(j2[0], 2.0)


class Scheduling(unittest.TestCase):
    def switch_intervals(self, e):
        used = [r for r in e.requests if r.get("used") and not r.get("initial")]
        return np.diff([r["arrival_tick"] for r in used])

    def test_h50_switches_about_once_per_execute_window(self):
        cfg = ex.ExecutorConfig(horizon=50, execute_ticks=25)
        e, records = run(cfg, latency=lambda rid: 8)
        intervals = self.switch_intervals(e)
        self.assertTrue(21 <= np.median(intervals) <= 25, intervals)
        self.assertFalse(any(r["hold"] for r in records))

    def test_h25_falls_back_to_what_the_horizon_allows(self):
        cfg = ex.ExecutorConfig(horizon=25, execute_ticks=25)
        e, records = run(cfg, latency=lambda rid: 10)
        intervals = self.switch_intervals(e)
        self.assertTrue(10 <= np.median(intervals) <= 14, intervals)
        self.assertFalse(any(r["hold"] for r in records))

    def test_delay_estimate_follows_replies_not_the_initial_one(self):
        cfg = ex.ExecutorConfig(bootstrap_delay_ticks=8)
        e, _ = run(cfg, latency=lambda rid: 5, ticks=200)
        self.assertEqual(e.delay.ticks, 5)

    def test_expired_reply_is_discarded_and_holds_are_logged(self):
        cfg = ex.ExecutorConfig(horizon=25, execute_ticks=25, rtc=False)
        e, records = run(cfg, latency=lambda rid: 40 if rid == 1 else 6, ticks=150)
        self.assertIn("expired_on_arrival", [r.get("discard_reason") for r in e.requests])
        self.assertTrue(any(r["hold"] for r in records))
        self.assertFalse(records[-1]["hold"])                    # recovers with the next reply


    def test_the_arm_waits_from_half_a_chunk_on(self):
        """The limit b601_rollout.latency_check tells the operator about."""
        for horizon in (50, 30):
            cfg = ex.ExecutorConfig(horizon=horizon, execute_ticks=25, rtc=False)
            for latency, waits in ((horizon // 2, False), (horizon // 2 + 2, True)):
                _, records = run(cfg, latency=lambda rid: latency)
                self.assertEqual(any(r["hold"] for r in records[100:]), waits, (horizon, latency))


class RealTimeChunking(unittest.TestCase):
    def test_prefix_is_what_the_executor_will_issue(self):
        e = make(ex.ExecutorConfig(bootstrap_delay_ticks=6))
        e.begin_request(0)
        e.install_initial(ramp_chunk(0, 50))
        for tick in range(1, 20):
            e.step(tick)
        context = e.begin_request(20)
        self.assertEqual(context["sampling"], "rtc")
        self.assertEqual(context["prefix_horizon"], 30)          # chunk 0 covers ticks 0-49
        expected = e.predicted_commands(20) / DIRECTION
        np.testing.assert_allclose(context["previous_actions"], expected, atol=1e-5)
        command, _ = e.step(20)
        np.testing.assert_allclose(context["previous_actions"][0] * DIRECTION, command, atol=1e-4)
        wire = e.wire_rtc(context)
        self.assertEqual(wire["protocol"], ex.RTC_PROTOCOL)
        self.assertEqual((wire["previous_actions"].shape, wire["inference_delay"], wire["prefix_horizon"]), ((50, 7), 6, 30))

    def test_falls_back_when_the_window_does_not_exist(self):
        e = make(ex.ExecutorConfig(horizon=25, bootstrap_delay_ticks=13))
        e.begin_request(0)
        e.install_initial(ramp_chunk(0, 25))
        context = e.begin_request(5)
        self.assertEqual((context["sampling"], context["rtc_fallback_reason"]), ("plain", "delay_exceeds_half_horizon"))
        self.assertIsNone(e.wire_rtc(context))

    def test_a_policy_that_honours_the_prefix_leaves_no_seam(self):
        cfg = ex.ExecutorConfig(horizon=50, execute_ticks=25, crossfade_ticks=0)

        def honouring(context):   # ideal RTC: copy the frozen + overlapping prefix, new offset afterwards
            fresh = ramp_chunk(context["observation_tick"], 50, offset=2.0 * (context["request_id"] % 2), speed=0.2)
            if context["sampling"] == "rtc":
                fresh[:context["prefix_horizon"]] = context["previous_actions"][:context["prefix_horizon"]]
            return fresh
        # 0.2 deg/tick keeps J2 inside its joint limits for the whole run (clipped commands would differ from the plan)
        e, _ = run(cfg, latency=lambda rid: 8, policy=honouring, speed=0.2)
        self.assertTrue(all(r["sampling"] == "rtc" for r in e.requests if r.get("used") and not r.get("initial")))
        seams = [r["seam_vs_old_plan_deg"] for r in e.requests if r.get("used") and not r.get("initial")]
        self.assertLess(max(seams), 1e-4)                         # float32 on the wire
        frozen = [r["rtc_frozen_error_deg"] for r in e.requests if "rtc_frozen_error_deg" in r]
        self.assertTrue(frozen and max(frozen) < 1e-4)


class WireFormat(unittest.TestCase):
    def test_observation_resize_jpeg_and_msgpack_round_trip(self):
        rng = np.random.default_rng(0)
        images = {key: rng.integers(0, 256, (480, 640, 3), dtype=np.uint8) for key in client.CAMERAS}
        prepared = client.prepare_observation(images, START)
        for key in client.CAMERAS:
            self.assertEqual(prepared[key].shape, (224, 224, 3))
            self.assertEqual(int(prepared[key][:27].max()), 0)    # 640x480 -> 224x168 + 28 zero rows each side
        request = client.unpackb(client.packb(client.build_request(prepared, {"x": np.arange(3)})))
        self.assertEqual(request[client.TRANSPORT_KEY], client.JPEG_RGB)
        with client.Image.open(io.BytesIO(request[client.CAMERAS[0]]), formats=("JPEG",)) as picture:   # as a server reads it
            decoded = np.array(picture.convert("RGB"), dtype=np.uint8)
        self.assertEqual(decoded.shape, (224, 224, 3))
        self.assertLess(np.abs(decoded[40:180].astype(int) - prepared[client.CAMERAS[0]][40:180]).mean(), 40)
        np.testing.assert_array_equal(request["b601_rtc"]["x"], np.arange(3))


class ImagePrep(unittest.TestCase):
    """Servers that announce image_prep: the task's own copy of the training's picture code is used, or nothing is."""
    PREP = "test-crop-v1"

    def setUp(self):
        rng = np.random.default_rng(0)
        self.images = {key: rng.integers(0, 256, (480, 640, 3), dtype=np.uint8) for key in client.CAMERAS}
        self.use_task(b601_task.load_task(CROP_TASK))
        self.addCleanup(client.image_functions.cache_clear)

    def use_task(self, task):
        patcher = patch.object(b601_task, "current_task", lambda: task)
        patcher.start()
        self.addCleanup(patcher.stop)
        client.image_functions.cache_clear()
        return task

    def changed_task(self, **entry):
        """The crop task with another inference.image_prep entry, in a scratch directory."""
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        task = b601_task.Task(b601_task.merged(b601_task.load_task(CROP_TASK),
                                               {"inference": {"image_prep": {self.PREP: None}}}))
        task["inference"]["image_prep"] = {self.PREP: entry}
        task["_dir"] = str(folder)
        self.use_task(task)
        return folder

    def test_pixels(self):
        import cv2
        before = {key: value.copy() for key, value in self.images.items()}
        prepared = client.prepare_observation(self.images, START, image_prep=self.PREP)
        overhead, wrist = client.CAMERAS
        mask = np.array(client.Image.open(Path(CROP_TASK) / "patch.png").convert("RGB"))
        expected = self.images[overhead].copy()
        expected[0:160, 400:640] = mask                                        # mask first, then crop x120 y0 400x400
        expected = cv2.resize(expected[0:400, 120:520], (224, 224), interpolation=cv2.INTER_AREA)
        np.testing.assert_array_equal(prepared[overhead], expected)
        self.assertEqual(int(prepared[wrist][:28].max()), 0)                   # the wrist picture stays whole
        np.testing.assert_array_equal(prepared[wrist][28:196],
                                      cv2.resize(self.images[wrist], (224, 168), interpolation=cv2.INTER_AREA))
        self.assertEqual(prepared[client.IMAGE_PREP_KEY], self.PREP)
        for key in client.CAMERAS:
            np.testing.assert_array_equal(self.images[key], before[key])       # the recorder still needs these

    def test_servers_without_image_prep_get_the_plain_request(self):
        prepared = client.prepare_observation(self.images, START)
        self.assertEqual(set(prepared), {*client.CAMERAS, "observation.state", "prompt"})
        for key in client.CAMERAS:
            np.testing.assert_array_equal(prepared[key], client.resize_with_pad(self.images[key]))

    def test_refused_unless_the_task_says_how(self):
        with self.assertRaisesRegex(b601_task.ConfigError, "something-newer"):
            client.image_functions("something-newer")
        self.use_task(b601_task.load_task("tissue-pick"))                      # the crop never reaches another task
        with self.assertRaisesRegex(b601_task.ConfigError, "没有配置"):
            client.image_functions(self.PREP)

    def test_wrong_files_fail_before_the_arm_moves(self):
        source = Path(CROP_TASK)
        folder = self.changed_task(module="crop.py", overhead_patch="small.png")
        with self.assertRaisesRegex(b601_task.ConfigError, "找不到"):
            client.image_functions(self.PREP)
        shutil.copy(source / "crop.py", folder)
        client.Image.new("RGB", (10, 10)).save(folder / "small.png")
        with self.assertRaisesRegex(ValueError, "遮挡图"):                     # found by the blank trial picture
            client.image_functions(self.PREP)
        folder = self.changed_task(module="half.py")
        (folder / "half.py").write_text("def prep_wrist(rgb): return rgb\n"
                                        "def prep_overhead(rgb, patch=None): return rgb\n", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "应为 uint8"):
            client.image_functions(self.PREP)
        self.changed_task(module="half.py", crop=[0, 0, 1, 1])
        with self.assertRaisesRegex(b601_task.ConfigError, "不能有别的项"):
            client.image_functions(self.PREP)

    def serve(self, **extra):
        """A policy server on this PC that keeps the requests it gets."""
        from websockets.sync.server import serve
        requests = []

        def handler(ws):
            ws.send(client.packb({"action_horizon": 50, client.TRANSPORT_KEY: client.JPEG_RGB, **extra}))
            for message in ws:
                requests.append(client.unpackb(message))
                ws.send(client.packb({"actions": np.zeros((50, 7))}))
        running = serve(handler, "127.0.0.1", 0, compression=None, max_size=None)
        threading.Thread(target=running.serve_forever, daemon=True).start()
        self.addCleanup(running.shutdown)
        return running.socket.getsockname()[1], requests

    def test_rollout_link_follows_the_server(self):
        import b601_rollout
        for extra in ({}, {client.IMAGE_PREP_KEY: self.PREP}):
            port, requests = self.serve(**extra)
            link = b601_rollout.PolicyLink(port=port)
            try:
                actions, _ = link.submit(self.images, START).result(timeout=10)
            finally:
                link.close()
            self.assertEqual(actions.shape, (50, 7))
            self.assertEqual(requests[0].get(client.IMAGE_PREP_KEY), extra.get(client.IMAGE_PREP_KEY))
            expected = client.prepare_observation(self.images, START, image_prep=extra.get(client.IMAGE_PREP_KEY))
            for key in client.CAMERAS:
                self.assertEqual(requests[0][key], client.encode_jpeg(expected[key]))

    def test_connection_is_refused_for_a_task_without_it(self):
        import b601_rollout
        self.use_task(b601_task.load_task("tissue-pick"))
        port, requests = self.serve(**{client.IMAGE_PREP_KEY: self.PREP})
        with self.assertRaisesRegex(b601_task.ConfigError, "没有配置"):         # not "start the server first"
            b601_rollout.PolicyLink(port=port)
        self.assertEqual(requests, [])


class StartUp(unittest.TestCase):
    """b601_rollout before anything is opened: the first connection and the latency check, against a server on this PC."""

    def serve(self, *, delay=lambda n: 0.0, timing=None, fail_at=None):
        from websockets.exceptions import ConnectionClosed
        from websockets.sync.server import serve
        requests = []

        def handler(ws):
            ws.send(client.packb({"action_horizon": 50, client.TRANSPORT_KEY: client.JPEG_RGB,
                                  ex.RTC_KEY: ex.RTC_PROTOCOL}))
            for message in ws:
                request = client.unpackb(message)
                requests.append(request)
                if fail_at is not None and len(requests) >= fail_at:
                    ws.send("boom")
                    return
                time.sleep(delay(len(requests)))
                try:
                    ws.send(client.packb({"actions": np.zeros((50, 7)), **(timing or {}),
                                          ex.RTC_KEY: request.get(ex.RTC_KEY)}))
                except ConnectionClosed:         # the client gave up waiting
                    return
        running = serve(handler, "127.0.0.1", 0, compression=None, max_size=None)
        threading.Thread(target=running.serve_forever, daemon=True).start()
        self.addCleanup(running.shutdown)
        return running.socket.getsockname()[1], requests

    def check(self, config=None, **server_options):
        import b601_rollout as ro
        port, requests = self.serve(**server_options)
        link, screen = ro.PolicyLink(port=port), io.StringIO()
        self.addCleanup(link.close)
        with redirect_stdout(screen):
            result = ro.latency_check(link, config or ex.ExecutorConfig())
        return result, screen.getvalue(), requests, link

    def test_like_a_take_and_the_first_request_does_not_count(self):
        result, screen, requests, _ = self.check(delay=lambda n: 0.6 if n == 1 else 0.02,
                                                 timing={"server_timing": {"infer_ms": 15.0}})
        self.assertEqual(len(requests), 6)
        self.assertIsNone(requests[0].get(ex.RTC_KEY))
        for request in requests[1:]:
            self.assertEqual(int(request[ex.RTC_KEY]["inference_delay"]), 8)
        for key in client.CAMERAS:
            self.assertTrue(3000 < len(requests[0][key]) < 8000, len(requests[0][key]))      # as a real picture
        self.assertLess(result["slowest_ms"], 400)
        self.assertEqual(result["limit_ms"], 1000)
        self.assertIn("推理延迟：测了 5 次", screen)
        self.assertIn("服务器算 15 毫秒", screen)
        self.assertNotIn("注意", screen)

    def test_slow_is_only_a_reminder(self):
        config = ex.ExecutorConfig(horizon=50, execute_ticks=25)
        with patch("b601_rollout.PERIOD", 0.002):            # 1 s becomes 50 ms, so the test is quick
            result, screen, _, link = self.check(config, delay=lambda n: 0.08)
            self.assertIn("走一段停一下", screen)
            self.assertNotIn("服务器算", screen)               # this server does not say its own time
            _, screen, _, _ = self.check(config, delay=lambda n: 0.15 if n == 4 else 0.0)
            self.assertIn("偶尔停一下", screen)
        self.assertGreater(result["median_ms"], result["limit_ms"])
        self.assertEqual(link.submit({k: np.zeros((480, 640, 3), np.uint8) for k in client.CAMERAS}, START)
                         .result(timeout=10)[0].shape, (50, 7))

    def test_a_failed_check_does_not_stop_the_program(self):
        import b601_rollout as ro
        result, screen, _, _ = self.check(fail_at=3)
        self.assertIsNone(result)
        self.assertIn("没测出来", screen)
        self.assertIn("照常往下", screen)
        with patch.object(ro.PolicyLink.__init__, "__defaults__", (ro.LOCAL_PORT, 0.2, None)):
            result, screen, _, _ = self.check(delay=lambda n: 1.0)
        self.assertIsNone(result)
        self.assertIn("没有回来", screen)

    def test_no_answer_is_not_called_a_server_that_was_not_started(self):
        import b601_rollout as ro
        with socket.create_server(("127.0.0.1", 0)) as mute, patch.object(ro, "FIRST_CONNECT_TIMEOUT_S", 0.4):
            with self.assertRaisesRegex(RuntimeError, "可能是网络太慢，也可能是服务没启动"):
                ro.PolicyLink(port=mute.getsockname()[1])
        with patch("websockets.sync.client.connect", side_effect=ConnectionRefusedError("refused")):
            with self.assertRaisesRegex(RuntimeError, "先把推理服务启动起来"):
                ro.PolicyLink()

    def test_a_server_that_does_not_follow_the_contract_is_told_so(self):
        import b601_rollout as ro
        from websockets.sync.server import serve
        for metadata, missing in (({"action_horizon": 50}, "b601_image_transport"),
                                  ({client.TRANSPORT_KEY: client.JPEG_RGB}, "action_horizon")):
            running = serve(lambda ws, said=metadata: ws.send(client.packb(said)), "127.0.0.1", 0,
                            compression=None, max_size=None)
            threading.Thread(target=running.serve_forever, daemon=True).start()
            self.addCleanup(running.shutdown)
            with self.assertRaisesRegex(RuntimeError, "第一条消息不对：没有 " + missing):   # not "start the server"
                ro.PolicyLink(port=running.socket.getsockname()[1])

    def test_only_the_first_connection_waits_longer(self):
        import b601_rollout as ro
        waits = []

        class Client:
            metadata, horizon, rtc_supported, image_prep, ws = {}, 50, True, None, object()

            def __init__(self, **options):
                waits.append((options["timeout"], options.get("open_timeout")))

            def infer(self, *_):
                return np.zeros((50, 7)), {}

            def close(self):
                pass
        with patch.object(client, "PolicyClient", Client):
            link = ro.PolicyLink()
            self.addCleanup(link.close)
            link._drop()
            link.submit({k: np.zeros((480, 640, 3), np.uint8) for k in client.CAMERAS}, START).result(timeout=10)
        self.assertEqual(waits, [(5.0, 20.0), (5.0, None)])


if __name__ == "__main__":
    unittest.main()
