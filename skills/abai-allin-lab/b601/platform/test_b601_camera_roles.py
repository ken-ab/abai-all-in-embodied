"""Offline tests: which camera is the overhead one is decided on the pictures, not on USB instance IDs.

    python -X utf8 -m unittest test_b601_camera_roles -v

Two cameras of the same model report the same serial number, so Windows numbers whichever it finds first by
serial and the other by its USB port: after a replug, a new port or a reboot the IDs of the two can swap. No
camera is opened here: stand-in cameras show made-up pictures, and the reference is a made-up one too.
"""

import b601_testenv  # noqa: F401  (first: sample rig, task and calibration instead of this PC's)

import contextlib
import functools
import io
import json
from pathlib import Path
import shutil
import tempfile
import threading
from time import perf_counter
import unittest
from unittest import mock

import cv2
import numpy as np

import b601_view_alignment as va
import rebot_capture as rc

# Made-up instance IDs in the shape Windows gives them.
SERIAL = r"USB\VID_0000&PID_0002&MI_00\6&AAAAAAA&0&0000"         # the one Windows found first
PORT2 = r"USB\VID_0000&PID_0002&MI_00\7&BBBBBBBB&0&0000"         # the other one, numbered by its port
PORT1 = r"USB\VID_0000&PID_0002&MI_00\7&CCCCCCCC&0&0000"         # ... on another port
LAPTOP = r"USB\VID_0000&PID_0001&MI_00\6&DDDDDDDD&0&0000"        # the laptop's own camera, always there
SETUP_LAYOUT = [("setup.cmd 检测到的接法", None, {"wrist": (PORT2,), "overhead": (SERIAL,)})]
AUDIO = r"@device_cm_{33d9a762-90c8-11d0-bd43-00a0c911ce86}\wave_{c8a03c0f}"


def monikers(*device_ids):
    return [rc.video_moniker(d) for d in device_ids] + [AUDIO]


def scene(seed, size=(480, 640)):
    """A textured picture: two pictures with different seeds share no marks."""
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, (size[0] // 8, size[1] // 8), dtype=np.uint8)
    grey = cv2.resize(small, (size[1], size[0]), interpolation=cv2.INTER_CUBIC)
    return cv2.cvtColor(cv2.GaussianBlur(grey, (5, 5), 0), cv2.COLOR_GRAY2BGR)


class Ids(unittest.TestCase):
    def test_moniker_round_trip(self):
        for device_id in (SERIAL, PORT2, LAPTOP):
            self.assertEqual(rc.moniker_device_id(rc.video_moniker(device_id)), device_id)
        self.assertIsNone(rc.moniker_device_id(AUDIO))
        self.assertEqual(rc.camera_model(SERIAL), "vid_0000&pid_0002")

    def test_only_cameras_of_the_configured_model(self):
        listed = monikers(LAPTOP, SERIAL, PORT1)
        self.assertEqual(rc.same_model_cameras(listed, SETUP_LAYOUT), [(1, SERIAL), (2, PORT1)])

    def test_new_port_is_taken_only_when_the_pictures_will_decide(self):
        """The wrist camera moved to port 1: its ID is new. Without a reference that is still an error."""
        listed = monikers(LAPTOP, SERIAL, PORT1)
        found = rc.directshow_cameras(listed, guess=True, layouts=SETUP_LAYOUT)
        self.assertEqual(found, {"overhead": (1, SERIAL), "wrist": (2, PORT1)})
        self.assertEqual(rc.directshow_cameras(listed, layouts=SETUP_LAYOUT), {"overhead": (1, SERIAL)})
        with mock.patch.object(rc, "CAMERA_LAYOUTS", SETUP_LAYOUT), self.assertRaises(rc.CameraFrameError):
            rc.require_cameras(listed)

    def test_three_of_a_kind_is_not_guessed(self):
        third = r"USB\VID_0000&PID_0002&MI_00\7&EEEEEEE&0&0000"
        found = rc.directshow_cameras(monikers(SERIAL, PORT1, third), guess=True, layouts=SETUP_LAYOUT)
        self.assertEqual(found, {"overhead": (0, SERIAL)})


class Verdict(unittest.TestCase):
    def test_cases(self):
        yes, no = {"valid": True}, {"valid": False}
        self.assertEqual(rc.view_verdict(yes, no), "ok")
        self.assertEqual(rc.view_verdict(no, yes), "swapped")
        self.assertEqual(rc.view_verdict(no, no), "neither")
        self.assertEqual(rc.view_verdict(yes, yes), "both")
        self.assertEqual(rc.view_verdict(None, yes), "swapped")      # no frame from one camera is not a match

    def test_overhead_view_undoes_the_wrist_rotation(self):
        bgr = scene(1)
        rgb_as_wrist = cv2.cvtColor(cv2.rotate(bgr, cv2.ROTATE_180), cv2.COLOR_BGR2RGB)
        self.assertTrue(np.array_equal(rc.overhead_view(rgb_as_wrist, 180, 0), bgr))
        self.assertTrue(np.array_equal(rc.overhead_view(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), 0, 0), bgr))


class FakeCamera:
    """Stands in for LeRobot's OpenCVCamera: delivers a fixed picture, already turned by its rotation, always as a
    fresh frame."""
    # DirectShow index -> BGR picture as the camera sees it (unrotated); or {role: picture} when what it shows
    # depends on the settings of the role it is opened as (e.g. the focus); or [picture, ...], one per opening,
    # where None is an opening that fails
    pictures = {}
    opened = []

    def __init__(self, config):
        self.config = config
        self.frame_lock = threading.Lock()
        self.latest_frame = None
        self.height, self.width = 480, 640

    @property
    def latest_timestamp(self):
        return None if self.latest_frame is None else perf_counter()

    def connect(self):
        bgr = self.pictures[self.config.index_or_path]
        if isinstance(bgr, list):
            bgr = bgr[min(FakeCamera.opened.count(self.config.index_or_path), len(bgr) - 1)]
        FakeCamera.opened.append(self.config.index_or_path)
        if bgr is None:
            raise OSError("made up: the camera does not open this time")
        if isinstance(bgr, dict):
            bgr = bgr["wrist" if int(self.config.rotation or 0) == 180 else "overhead"]
        if int(self.config.rotation or 0) == 180:
            bgr = cv2.rotate(bgr, cv2.ROTATE_180)
        self.latest_frame = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

    def disconnect(self):
        pass


class ByView(unittest.TestCase):
    """open_bound_cameras with stand-in cameras and a made-up overhead reference."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.overhead_scene, self.wrist_scene = scene(7), scene(8)
        reference = self.tmp / "overhead-reference.jpg"
        cv2.imwrite(str(reference), self.overhead_scene)
        marks = self.tmp / "overhead-landmarks.json"
        marks.write_text(json.dumps({"landmarks": [{"name": "标志", "box": [200, 150, 280, 230]},
                                                   {"name": "角", "box": [420, 300, 500, 380]}]}), encoding="utf-8")
        # The sample rig's stream settings, wrist turned 180 and overhead not, as on the B601; no fixed controls.
        configs = {role: {**{k: v for k, v in config.items() if k != "controls"},
                          "rotation": 180 if role == "wrist" else 0}
                   for role, config in rc.camera_configs().items()}
        self.listed = monikers(LAPTOP, SERIAL, PORT2)
        self.locks = []     # (index, role) each time a camera's fixed controls are applied

        def lock(camera, name, device_id, controls):
            self.locks.append((camera.config.index_or_path, name))

        for patch in (mock.patch.object(va, "REFERENCE", reference), mock.patch.object(va, "LANDMARKS", marks),
                      mock.patch.object(rc, "CAMERA_LAYOUTS", SETUP_LAYOUT),
                      mock.patch.object(rc, "camera_configs", lambda: configs),
                      mock.patch.object(rc, "dshow_monikers", lambda: self.listed),
                      mock.patch.object(rc, "lock_camera_controls", lock),
                      # fewer, quicker tries than on the rig, so the cases where nothing matches stay fast
                      mock.patch.object(rc, "roles_from_view",
                                        functools.partial(rc.roles_from_view, tries=2, pause_s=0)),
                      mock.patch("lerobot.cameras.opencv.camera_opencv.OpenCVCamera", FakeCamera)):
            patch.start()
            self.addCleanup(patch.stop)

    def open(self, pictures, unsure="stop", optional_overhead=False):
        FakeCamera.pictures, FakeCamera.opened, self.locks[:] = pictures, [], []
        out = io.StringIO()
        with contextlib.redirect_stdout(out), rc.open_bound_cameras(
                unsure=unsure, optional_overhead=optional_overhead) as cameras:
            roles = {role: camera.config.index_or_path for role, camera in cameras.items()}
            ids = {role: camera.device_id for role, camera in cameras.items()}
        return roles, ids, out.getvalue()

    def shifted(self, bgr, dx=3, dy=-2):
        return cv2.warpAffine(bgr, np.float32([[1, 0, dx], [0, 1, dy]]), (bgr.shape[1], bgr.shape[0]),
                              borderMode=cv2.BORDER_REFLECT)

    def test_as_configured(self):
        roles, ids, screen = self.open({1: self.shifted(self.overhead_scene), 2: self.wrist_scene})
        self.assertEqual((roles, ids), ({"overhead": 1, "wrist": 2}, {"overhead": SERIAL, "wrist": PORT2}))
        self.assertIn("按画面认出俯视和腕部", screen)
        self.assertEqual(FakeCamera.opened, [2, 1])                          # opened once

    def test_ids_swapped_after_a_replug(self):
        """Same cables, the other camera found first: the IDs in the rig file now point the wrong way."""
        roles, ids, screen = self.open({1: self.wrist_scene, 2: self.shifted(self.overhead_scene)})
        self.assertEqual((roles, ids), ({"overhead": 2, "wrist": 1}, {"overhead": PORT2, "wrist": SERIAL}))
        self.assertIn("对调", screen)
        self.assertEqual(FakeCamera.opened, [2, 1, 1, 2])                    # reopened the other way round

    def test_new_port(self):
        self.listed = monikers(LAPTOP, SERIAL, PORT1)
        roles, _, _ = self.open({1: self.wrist_scene, 2: self.overhead_scene})
        self.assertEqual(roles, {"overhead": 2, "wrist": 1})

    def test_ids_swapped_and_the_overhead_camera_blurred_by_the_wrist_settings(self):
        """Opened as the wrist camera, the overhead one gets the wrist focus and shows only a blur: neither camera
        matches at first. Opened the other way round, with its own settings, it does."""
        blurred = cv2.GaussianBlur(self.overhead_scene, (0, 0), 12)
        roles, ids, screen = self.open({1: self.wrist_scene, 2: {"wrist": blurred, "overhead": self.overhead_scene}})
        self.assertEqual((roles, ids), ({"overhead": 2, "wrist": 1}, {"overhead": PORT2, "wrist": SERIAL}))
        self.assertIn("换过来重新打开再看一次", screen)
        self.assertIn("按画面认出俯视和腕部", screen)
        self.assertEqual(FakeCamera.opened, [2, 1, 1, 2])
        self.assertEqual(self.locks[-2:], [(1, "wrist"), (2, "overhead")])   # the settings of the roles found

    def test_reversed_says_the_ids_were_right(self):
        """The overhead view is blocked for a moment at the first opening, so neither matches; opened the other way
        round, the camera opened as the wrist one now matches. The IDs were right: back to them, checked again."""
        blocked = np.full_like(self.overhead_scene, 40)
        roles, ids, screen = self.open({1: [blocked, self.overhead_scene], 2: self.wrist_scene})
        self.assertEqual((roles, ids), ({"overhead": 1, "wrist": 2}, {"overhead": SERIAL, "wrist": PORT2}))
        self.assertIn("按编号重新打开再看一次", screen)
        self.assertIn("按画面认出俯视和腕部", screen)
        self.assertEqual(FakeCamera.opened, [2, 1, 1, 2, 2, 1])
        self.assertEqual(self.locks[-2:], [(2, "wrist"), (1, "overhead")])   # settings locked again the ID way

    def test_the_two_ways_contradict(self):
        """Neither, then the reversed way says the IDs were right, then the ID way still does not match: the
        recorder stops; the preview shows the cameras as the IDs say, as its message tells."""
        blocked = np.full_like(self.overhead_scene, 40)
        pictures = {1: [blocked, self.overhead_scene, blocked], 2: self.wrist_scene}
        with self.assertRaises(rc.CameraFrameError) as caught:
            self.open(pictures)
        self.assertIn("正着、反着各开了一次", str(caught.exception))
        roles, _, screen = self.open(pictures, unsure="guess")
        self.assertEqual(roles, {"overhead": 1, "wrist": 2})
        self.assertIn("先按 USB 设备 ID 显示画面", screen)
        self.assertEqual(self.locks[-2:], [(2, "wrist"), (1, "overhead")])

    def test_the_matching_camera_keeps_changing(self):
        """Made up: whichever way the cameras are opened, the one opened as the wrist camera is the one that
        matches. No way is trusted: the recorder stops; the preview shows the cameras as the IDs say."""
        blocked = np.full_like(self.overhead_scene, 40)
        pictures = {1: [blocked, self.overhead_scene, blocked],
                    2: [self.wrist_scene, self.wrist_scene, self.overhead_scene]}
        with self.assertRaises(rc.CameraFrameError) as caught:
            self.open(pictures)
        self.assertIn("对得上俯视参考的那台前后不一致", str(caught.exception))
        self.assertEqual(FakeCamera.opened, [2, 1, 1, 2, 2, 1])
        roles, _, screen = self.open(pictures, unsure="guess")
        self.assertEqual((roles, FakeCamera.opened), ({"overhead": 1, "wrist": 2}, [2, 1, 1, 2, 2, 1]))
        self.assertIn("相机已按 USB 设备 ID打开", screen)
        self.assertEqual(self.locks[-2:], [(2, "wrist"), (1, "overhead")])

    def test_neither_matches_stops_the_recorder(self):
        """A bumped or dark overhead camera: after trying both ways a recorder stops and says why; the preview
        shows the cameras as the IDs say, with their settings, as its message tells."""
        pictures = {1: scene(9), 2: self.wrist_scene}
        with self.assertRaises(rc.CameraFrameError) as caught:
            self.open(pictures)
        self.assertIn("正着、反着各开了一次，两台相机的画面都对不上俯视参考", str(caught.exception))
        self.assertEqual(FakeCamera.opened, [2, 1, 1, 2])                    # tried the other way round too
        roles, _, screen = self.open(pictures, unsure="guess")
        self.assertEqual(roles, {"overhead": 1, "wrist": 2})
        self.assertIn("先按 USB 设备 ID 显示画面", screen)
        self.assertIn("相机已按 USB 设备 ID打开", screen)
        self.assertEqual(FakeCamera.opened, [2, 1, 1, 2, 2, 1])              # back to the ID way, not checked
        self.assertEqual(self.locks[-2:], [(2, "wrist"), (1, "overhead")])

    def test_both_match_stops(self):
        """Made up: the wrist camera also looks straight at the mat (darker, so it is not the same picture twice).
        Reversing would not help, so it stops at once; the preview shows them as the IDs say."""
        dimmer = cv2.convertScaleAbs(self.overhead_scene, alpha=0.6, beta=90)
        with self.assertRaises(rc.CameraFrameError) as caught:
            self.open({1: self.overhead_scene, 2: dimmer})
        self.assertIn("都对得上俯视参考", str(caught.exception))
        self.assertEqual(FakeCamera.opened, [2, 1])
        roles, _, screen = self.open({1: self.overhead_scene, 2: dimmer}, unsure="guess")
        self.assertEqual((roles, FakeCamera.opened), ({"overhead": 1, "wrist": 2}, [2, 1]))
        self.assertIn("先按 USB 设备 ID 显示画面", screen)

    def test_reversed_both_match(self):
        """Neither at first, both after reversing (made up): stops; the preview goes back to the ID way."""
        dimmer = cv2.convertScaleAbs(self.overhead_scene, alpha=0.6, beta=90)
        blocked = np.full_like(self.overhead_scene, 40)
        pictures = {1: [blocked, self.overhead_scene], 2: {"overhead": dimmer, "wrist": blocked}}
        with self.assertRaises(rc.CameraFrameError) as caught:
            self.open(pictures)
        self.assertIn("正着、反着各开了一次，两台相机的画面都对得上俯视参考", str(caught.exception))
        roles, _, screen = self.open(pictures, unsure="guess")
        self.assertEqual((roles, FakeCamera.opened), ({"overhead": 1, "wrist": 2}, [2, 1, 1, 2, 2, 1]))

    def test_reversed_but_one_camera_did_not_open(self):
        """A recorder that can do without the overhead camera (optional_overhead): on the reopening the other way
        round the camera now taken as overhead does not open, so that way round cannot be checked on the pictures.
        It is not handed out: the recorder stops; the preview goes back to the cameras as the IDs say."""
        nothing_matches = {1: scene(9), 2: [self.wrist_scene, None, self.wrist_scene]}
        ids_swapped = {1: self.wrist_scene, 2: [self.overhead_scene, None]}
        for pictures in (nothing_matches, ids_swapped):
            with self.assertRaises(rc.CameraFrameError) as caught:
                self.open(pictures, optional_overhead=True)
            self.assertIn("没法按画面核对", str(caught.exception))
            self.assertEqual(FakeCamera.opened, [2, 1, 1, 2])
        roles, _, screen = self.open(nothing_matches, unsure="guess", optional_overhead=True)
        self.assertEqual((roles, FakeCamera.opened), ({"overhead": 1, "wrist": 2}, [2, 1, 1, 2, 2, 1]))
        self.assertIn("相机已按 USB 设备 ID打开", screen)
        self.assertEqual(self.locks[-2:], [(2, "wrist"), (1, "overhead")])

    def test_overhead_camera_not_open_at_first_is_as_before(self):
        """optional_overhead and the overhead camera does not open at the first opening: nothing to compare, the
        wrist camera is the one the IDs say, and the overhead pictures are black frames (unchanged behaviour)."""
        FakeCamera.pictures, FakeCamera.opened, self.locks[:] = {1: [None], 2: self.wrist_scene}, [], []
        out = io.StringIO()
        with contextlib.redirect_stdout(out), rc.open_bound_cameras(optional_overhead=True) as cameras:
            self.assertEqual(cameras["wrist"].config.index_or_path, 2)
        self.assertEqual((FakeCamera.opened, self.locks), ([2, 1], [(2, "wrist")]))
        self.assertIn("相机已按 USB 设备 ID打开", out.getvalue())

    def test_other_devices_may_come_and_go_while_opening(self):
        pictures = {1: self.overhead_scene, 2: self.wrist_scene}
        lists = iter([monikers(LAPTOP, SERIAL, PORT2), monikers(LAPTOP, SERIAL, PORT2) + [AUDIO + "2"]])
        with mock.patch.object(rc, "dshow_monikers", lambda: next(lists)):        # a headset was plugged in
            roles, _, _ = self.open(pictures)
        self.assertEqual(roles, {"overhead": 1, "wrist": 2})
        lists = iter([monikers(LAPTOP, SERIAL, PORT2), monikers(SERIAL, PORT2)])  # the cameras moved up one place
        with mock.patch.object(rc, "dshow_monikers", lambda: next(lists)), self.assertRaises(rc.CameraFrameError):
            self.open(pictures)

    def test_without_a_reference_ids_decide(self):
        with mock.patch.object(rc, "view_reference_available", lambda: False):
            roles, _, screen = self.open({1: self.wrist_scene, 2: self.overhead_scene})
        self.assertEqual(roles, {"overhead": 1, "wrist": 2})                  # as the rig file says
        self.assertIn("按 USB 设备 ID", screen)


if __name__ == "__main__":
    unittest.main()
