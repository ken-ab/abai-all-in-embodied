"""What this package adds to the recorder, with stand-ins: --check without a leader, a dry run that never powers the arm,
setup.cmd run again (other USB port) keeping the folder and the task, a task folder brought over from an older platform."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import b601_testenv  # noqa: F401  (first: sample rig, task and calibration instead of this PC's)
import numpy as np

import b601_setup as setup
import b601_task as bt
import rebot_follow as rf


class ReadOnlyCheck(unittest.TestCase):
    def run_check(self, *, leader):
        connected = []

        @contextmanager
        def both(*, read_only=False):
            connected.append(("both", read_only))
            yield "leader", SimpleNamespace(follower="follower")

        @contextmanager
        def follower_only(*, gravity=False, read_only=False):
            connected.append(("follower", read_only))
            yield SimpleNamespace(follower="follower")

        @contextmanager
        def cameras(**_):
            yield {}

        out, err = io.StringIO(), io.StringIO()
        picture = np.zeros((480, 640, 3), np.uint8)
        with (patch.object(rf, "leader_plugged_in", lambda: leader), patch.object(rf, "connect_disabled", both),
              patch.object(rf, "connect_follower_disabled", follower_only), patch.object(rf, "connect_cameras", cameras),
              patch.object(rf, "read_leader", lambda _: {joint: SimpleNamespace(filtered_deg=1.0) for joint in rf.JOINTS}),
              patch.object(rf, "read_follower", lambda _: dict.fromkeys(rf.JOINTS, 0.0)),
              patch.object(rf, "camera_frames", lambda _: ({"overhead": picture, "wrist": picture}, None)),
              patch.object(rf, "not_resting", lambda _: None),
              patch("sys.argv", ["rebot_follow.py", "--check"]), redirect_stdout(out), redirect_stderr(err)):
            code = rf.main()
        self.assertEqual((code, err.getvalue()), (0, ""))
        return connected, out.getvalue()

    def test_both_arms(self):
        connected, text = self.run_check(leader=True)
        self.assertEqual(connected, [("both", True)])
        self.assertIn("J7  主臂 +1.00°  从臂 +0.00°", text)
        self.assertIn("两臂七轴和两路相机通过检查。全程只读", text)

    def test_without_a_leader_only_the_follower_is_read(self):
        connected, text = self.run_check(leader=False)
        self.assertEqual(connected, [("follower", True)])
        self.assertIn("没找到主臂", text)
        self.assertIn("J7  从臂 +0.00°", text)
        self.assertIn("从臂七轴和两路相机通过检查。全程只读", text)


class DryRun(unittest.TestCase):
    """空跑: whatever happens after a take, the arm is never powered."""

    def session(self, takes, answers, **options):
        home = dict.fromkeys(rf.JOINTS, 1.0)
        limits = dict.fromkeys(rf.JOINTS, (-90.0, 90.0))
        power = SimpleNamespace(follower=SimpleNamespace(config=SimpleNamespace(joint_limits=limits)), needs_disable=False)
        returns, screen = [], io.StringIO()
        takes, answers = iter(takes), iter(answers)

        def take(*_):
            result = next(takes)
            if isinstance(result, Exception):
                raise result
            return rf.Take(5, 0, home, "q", None)

        @contextmanager
        def writer(*_, **__):
            yield None

        with tempfile.TemporaryDirectory() as tmp:
            def dataset(root, *_):
                root.mkdir(parents=True, exist_ok=True)
                return SimpleNamespace(num_episodes=0, save_episode=lambda: None, finalize=lambda: None)

            with (patch.object(rf, "TASK", SimpleNamespace(recordings_dir=Path(tmp))), patch.object(rf, "load_start_pose", lambda: dict(home)),
                  patch.object(rf, "open_dataset", dataset), patch.object(rf, "EpisodeWriter", writer),
                  patch.object(rf, "check_brightness", lambda *_: {}), patch.object(rf, "record_brightness", lambda *_: None),
                  patch.object(rf, "return_for_next_take", lambda *_: returns.append(1)),
                  patch("builtins.input", lambda *_: next(answers)), redirect_stdout(screen)):
                rf.record_session(None, power, {}, "dry", take_fn=take, header=["cycle_s"], **options)
        return returns, screen.getvalue()

    def test_no_return_after_a_take(self):
        self.assertEqual(self.session([1], ["", "q"], never_power=True)[0], [])
        self.assertEqual(self.session([1], ["", "q"])[0], [1])          # a real take checks and, if needed, goes home

    def test_off_the_start_pose_a_person_lays_it_back(self):
        off = rf.StartPoseNotReady("J1 比本批起始位偏 +5.00°。")
        returns, screen = self.session([off, 1], ["", "", "q"], never_power=True)
        self.assertEqual(returns, [])
        self.assertIn("按 Enter 复查起始姿态", screen)
        self.assertNotIn("自动回位", screen)
        returns, screen = self.session([off], ["", "", "q"])
        self.assertEqual(returns, [1])


class SetupAgain(unittest.TestCase):
    def test_folder_task_and_port_stay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "local.yaml"
            with patch.object(setup, "LOCAL_RIG", path):
                self.assertEqual(setup.previous_rig(), {})
                path.write_text("data_root: 'E:/b601 数据'\ndefault_task: cable-routing\nweb: {port: 11050}\n"
                                "task_data_roots: {cable-routing: 'F:/理线'}\n", encoding="utf-8")
                old = setup.previous_rig()
            text = setup.rig_text(python="p.exe", runtime="runtime", leader_port="COM7", follower_id="a", leader_id="b", wrist="w",
                                  overhead="o", wrist_rotation=180, default_task=old["default_task"], data_root=old["data_root"])
            path.write_text(setup.with_previous(text, old), encoding="utf-8")
            rig = bt.load_rig(path)
            self.addCleanup(bt.load_rig.cache_clear)
        self.assertEqual((rig.web.port, rig.default_task, rig.data_root), (11050, "cable-routing", "E:/b601 数据"))
        self.assertEqual(dict(rig.task_data_roots), {"cable-routing": "F:/理线"})


class OldTask(unittest.TestCase):
    def test_settings_the_platform_no_longer_has_are_ignored(self):
        """An older task.yaml may still have cameras.fixture_check: it loads, and the rest of `cameras` counts."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "old-task"
            folder.mkdir()
            (folder / "task.yaml").write_text(
                "schema: 1\nname: old-task\ntitle: 旧任务\ninstruction: Put the part in the hole.\n"
                "cameras:\n  controls: my-controls.yaml\n"
                "  fixture_check: {reference: fixture.png, part_box: [1, 2, 3, 4], mm_per_px: 0.7}\n", encoding="utf-8")
            task = bt.load_task(str(folder))
            self.addCleanup(bt.load_task.cache_clear)
            self.assertEqual(task.camera_controls_file.name, "my-controls.yaml")
            self.assertIn("旧任务", bt.describe(task, bt.load_rig()))


if __name__ == "__main__":
    unittest.main()
