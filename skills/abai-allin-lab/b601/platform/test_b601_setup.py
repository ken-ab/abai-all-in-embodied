"""Offline tests for the first-time setup (b601_setup.py): no camera is opened, nothing is written to the repo.

    python -X utf8 -m unittest test_b601_setup -v
"""

import contextlib
import io
import os
from pathlib import Path

import b601_testenv  # noqa: F401  (first: sample rig, task and calibration instead of this PC's)

import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import b601_setup as setup
import b601_task as bt

DSHOW = r"""Auto-detected sources for dshow:
  @device_pnp_\\?\usb#vid_0000&pid_0001&mi_00#6&aaaaaaaa&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global [Integrated Camera] (video)
  @device_pnp_\\?\usb#vid_0000&pid_0002&mi_00#7&bbbbbbbb&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global [UGREEN Camera] (video)
  @device_sw_{860BB310-5D01-11D0-BD3B-00A0C911CE86}\{A3FCE0F5-3493-419F-958A-ABA1250EC20B} [OBS Virtual Camera] (none)
  @device_pnp_\\?\usb#vid_0000&pid_0002&mi_00#6&ccccccc&0&0000#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\global [UGREEN Camera] (video)
  @device_cm_{33D9A762-90C8-11D0-BD43-00A0C911CE86}\wave_{C8A03C0F-4D6E-40B2-8604-7F75055BAF9E} [麦克风 (Realtek(R) Audio)] (audio)
"""


class Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        bt.load_rig.cache_clear()
        bt.load_task.cache_clear()

    def test_cameras_from_ffmpeg_list(self):
        devices = setup.parse_dshow(DSHOW)
        self.assertEqual([d["index"] for d in devices], [0, 1, 2, 3, 4])
        cameras = [d for d in devices if d["video"] and d["id"]]
        self.assertEqual([(c["index"], c["id"]) for c in cameras], [
            (0, r"USB\VID_0000&PID_0001&MI_00\6&AAAAAAAA&0&0000"),
            (1, r"USB\VID_0000&PID_0002&MI_00\7&BBBBBBBB&0&0000"),
            (3, r"USB\VID_0000&PID_0002&MI_00\6&CCCCCCC&0&0000")])
        self.assertEqual(cameras[1]["name"], "UGREEN Camera")

    def test_rig_file_loads(self):
        python = r"D:\B601 平台\.venv-lerobot\Scripts\python.exe"
        wrist, overhead = r"USB\VID_0000&PID_0002&MI_00\7&BBBBBBBB&0&0000", r"USB\VID_0000&PID_0002&MI_00\6&CCCCCCC&0&0000"
        text = setup.rig_text(python=python, runtime=self.tmp / "runtime", leader_port="COM7", follower_id="arm's 1",
                              leader_id="rebot_arm_102_leader", wrist=wrist, overhead=overhead, wrist_rotation=180,
                              default_task="tissue-pick", data_root=self.tmp / "数据")
        path = self.tmp / "local.yaml"
        path.write_text(text, encoding="utf-8")
        rig = bt.load_rig(str(path))
        self.assertEqual(rig.python, python.replace("\\", "/"))
        self.assertEqual(rig.runtime_dir() if "B601_RUNTIME" not in os.environ else Path(rig.runtime),
                         Path(rig.runtime))
        self.assertEqual((rig.leader.port, rig.follower.id, rig.follower.port), ("COM7", "arm's 1", "can0@1000000"))
        self.assertEqual(rig.camera_layouts(), [("setup.cmd 检测到的接法", None, {"wrist": (wrist,), "overhead": (overhead,)})])
        self.assertEqual((rig.cameras.rotation.wrist, rig.web.port), (180, 11024))
        task = bt.load_task("tissue-pick", str(path))
        self.assertEqual(task.recordings_dir, self.tmp / "数据" / "tissue-pick" / "recordings")

    def test_runtime_folder(self):
        old = self.tmp / "old-runtime"
        (old / "pcan/x64").mkdir(parents=True)
        (old / "ffmpeg").mkdir()
        (old / "pcan/x64/PCANBasic.dll").write_bytes(b"dll")
        (old / "ffmpeg/ffmpeg.exe").write_bytes(b"exe")
        self.assertEqual(setup.runtime_for(old / "pcan/x64/PCANBasic.dll", old / "ffmpeg/ffmpeg.exe"), (old, False))
        # An existing runtime folder is reused even when FFmpeg was found elsewhere too.
        loose = self.tmp / "winget/bin"
        loose.mkdir(parents=True)
        (loose / "ffmpeg.exe").write_bytes(b"exe2")
        (loose / "avcodec-61.dll").write_bytes(b"lib")
        self.assertEqual(setup.runtime_for(old / "pcan/x64/PCANBasic.dll", loose / "ffmpeg.exe"), (old, False))
        # Driver DLL (PEAK installs it in System32) and FFmpeg apart: gathered into <repo>/runtime.
        system32 = self.tmp / "Windows/System32"
        system32.mkdir(parents=True)
        (system32 / "PCANBasic.dll").write_bytes(b"dll")
        target, copy = setup.runtime_for(system32 / "PCANBasic.dll", loose / "ffmpeg.exe")
        self.assertEqual((target, copy), (bt.REPO / "runtime", True))
        self.assertEqual(setup.runtime_for(None, None), (bt.REPO / "runtime", True))
        into = self.tmp / "runtime"
        setup.gather_runtime(into, system32 / "PCANBasic.dll", loose / "ffmpeg.exe")
        self.assertEqual((into / "pcan/x64/PCANBasic.dll").read_bytes(), b"dll")
        self.assertEqual(sorted(p.name for p in (into / "ffmpeg").iterdir()), ["avcodec-61.dll", "ffmpeg.exe"])

    def test_yaml_quoting(self):
        import yaml
        for value in (r"USB\VID_0C45&PID_636F", "it's", "D:/数据 目录", "COM4"):
            self.assertEqual(yaml.safe_load(f"x: {setup.yaml_str(value)}")["x"], value)

    def test_the_wrist_camera_is_never_guessed(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch("builtins.input", side_effect=["", "4", "x", "2"]) as asked:
            self.assertEqual(setup.ask_number("腕部相机是几号？", ["1", "2", "3"]), "2")      # Enter is no answer
        self.assertEqual(asked.call_count, 4)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(setup.ask_number("腕部相机是几号？", ["1", "2"], yes=True))
            with mock.patch("builtins.input", side_effect=EOFError):                          # no keyboard
                self.assertIsNone(setup.ask_number("腕部相机是几号？", ["1", "2"]))
            with mock.patch("builtins.input", return_value=""):                               # the one that is left
                self.assertEqual(setup.ask_number("俯视相机是几号？", ["1", "3"], "1"), "1")

    def run_setup(self, *, wrist, yes=False, replies=None, **patches):
        """setup.main() with three made-up cameras and nothing written outside the scratch folder. `replies` answers
        the questions that contain its keys; every other question gets Enter. The questions end up in self.asked."""
        cameras = [{"index": i, "id": f"USB\\CAM{i}", "name": "cam", "video": True} for i in range(1, 4)]
        replies = {"腕部相机": wrist, **(replies or {})}
        self.asked = ""

        def answers(question=""):
            self.asked += question + "\n"
            return next((reply for key, reply in replies.items() if key in question), "")

        out = io.StringIO()
        made_up = dict(LOCAL_RIG=self.tmp / "local.yaml", PYTHON_FILE=self.tmp / "python.txt",
                       STATE_DIR=self.tmp, DEFAULT_DATA=self.tmp / "data", missing_modules=dict,
                       runtime_for=lambda *_: (self.tmp, False), find_ffmpeg=lambda _: self.tmp / "ffmpeg.exe",
                       pcan_adapter_present=lambda: ["OK"], serial_ports=list, usb_cameras=lambda _: cameras,
                       camera_sheet=lambda *_: True, make_shortcuts=lambda: True) | patches
        with mock.patch.multiple(setup, **made_up), \
                mock.patch("builtins.input", answers), contextlib.redirect_stdout(out):
            setup.main(["--yes"] if yes else [])
        return (self.tmp / "local.yaml").read_text(encoding="utf-8"), out.getvalue()

    def test_cameras_in_the_rig_file(self):
        rig, screen = self.run_setup(wrist="2")
        self.assertIn("wrist: ['USB\\CAM2']", rig)
        self.assertIn("overhead: ['USB\\CAM1']", rig)
        self.assertNotIn("还没选哪台", screen)
        rig, screen = self.run_setup(wrist="", yes=True)
        self.assertNotIn("USB\\CAM", rig)
        self.assertIn("还没选哪台是腕部相机", screen)

    def test_run_again_keeps_what_a_person_added(self):
        """Running setup.cmd again (new USB ports) detects the hardware anew but keeps this PC's own programs and
        anything else added by hand."""
        import yaml
        extra = [{"name": "我的实验", "script": "D:/我的 实验/run.py",
                  "options": [{"label": "空跑：不上力", "args": ["--mode", "x", "--dry-run"]}, {"label": "正式", "args": []}]}]
        (self.tmp / "local.yaml").write_text(yaml.safe_dump({
            "schema": 1, "web": {"port": 11025}, "default_task": "tissue-pick", "data_root": str(self.tmp / "data"),
            "cameras": {"layouts": [{"name": "old", "wrist": ["USB\\OLD"], "overhead": ["USB\\OLD2"]}]},
            "task_data_roots": {"tissue-pick": "E:/x"}, "extra_programs": extra, "my_note": {"a": 1}, "empty": {}},
            allow_unicode=True), encoding="utf-8")
        text, _ = self.run_setup(wrist="2")
        new = yaml.safe_load(text)
        self.assertEqual((new["extra_programs"], new["my_note"]), (extra, {"a": 1}))
        self.assertNotIn("empty", new)
        self.assertEqual((new["web"]["port"], new["task_data_roots"]), (11025, {"tissue-pick": "E:/x"}))
        self.assertEqual(new["cameras"]["layouts"][0]["wrist"], ["USB\\CAM2"])         # detected again, not kept
        rig = bt.load_rig(str(self.tmp / "local.yaml"))
        self.assertEqual(rig.extra_programs()[0]["options"], [("空跑：不上力", ["--mode", "x", "--dry-run"]), ("正式", [])])
        self.assertEqual(len(list((self.tmp / "backup").glob("local-*.yaml"))), 1)
        again, _ = self.run_setup(wrist="2")                                             # and once more: no duplicates
        self.assertEqual(yaml.safe_load(again), new)

    def test_a_task_copied_in_can_be_picked(self):
        """A tasks\\<name> folder brought over from an older install: setup asks which one, no hand edit afterwards."""
        import yaml
        self.run_setup(wrist="2")
        self.assertIn("以前录过的，填原来那个文件夹", self.asked)
        self.assertNotIn("默认用哪个任务", self.asked)                                   # one task: nothing to ask
        self.assertIn("选 n 就先用示例任务", self.asked)
        both = dict(available_tasks=lambda: ["cable-routing", "tissue-pick"])
        text, screen = self.run_setup(wrist="2", replies={"默认用哪个任务": "cable-routing"}, **both)
        self.assertEqual(yaml.safe_load(text)["default_task"], "cable-routing")
        self.assertIn("cable-routing、tissue-pick", screen)
        self.assertIn("选 n 就用「cable-routing」", self.asked)
        text, screen = self.run_setup(wrist="2", **both)                                 # Enter keeps the last one
        self.assertEqual(yaml.safe_load(text)["default_task"], "cable-routing")
        text, screen = self.run_setup(wrist="2", replies={"默认用哪个任务": "no-such-task"}, **both)
        self.assertEqual(yaml.safe_load(text)["default_task"], "cable-routing")
        self.assertIn("没有「no-such-task」这个任务", screen)

    def test_no_winget_is_not_a_crash(self):
        """Windows without winget and without FFmpeg: setup does not try to run it; it says where to put ffmpeg.exe."""
        with mock.patch.object(setup.shutil, "which", return_value=None), \
                mock.patch.object(setup.subprocess, "run", side_effect=AssertionError("ran something")):
            _, screen = self.run_setup(wrist="", yes=True, find_ffmpeg=lambda _: None)
        self.assertNotIn("用 winget 安装", screen)
        self.assertIn("没有 winget", screen)
        self.assertIn(str(Path("runtime") / "ffmpeg"), screen)

    @unittest.skipUnless(os.name == "nt", "setup.cmd")
    def test_check_never_installs(self):
        """setup.cmd --check on a PC with Python 3.12 and Git but no LeRobot yet: it says so and stops. No question
        about the 3 GB, even when something answers Y, and no .venv-lerobot."""
        if sys.version_info[:2] != (3, 12):
            self.skipTest("needs a Python 3.12 to stand in for the one setup.cmd looks for")
        shutil.copy(bt.REPO / "setup.cmd", self.tmp)
        (self.tmp / "platform").mkdir()
        (self.tmp / "platform/_env.cmd").write_text("@exit /b 1\r\n", encoding="ascii")   # no Python with LeRobot
        system32 = Path(os.environ["SystemRoot"]) / "System32"
        tools = self.tmp / "tools"
        tools.mkdir()
        shutil.copy(system32 / "where.exe", tools / "git.exe")                           # `where git` only looks for the file
        path = os.pathsep.join(map(str, (tools, Path(sys.executable).parent, system32)))
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("PATH", "B601_PYTHON")} | {"PATH": path}
        for arguments in (["--check"], ["--yes", "--check"]):
            done = subprocess.run([str(system32 / "cmd.exe"), "/c", str(self.tmp / "setup.cmd"), *arguments], env=env,
                                  timeout=60, input=b"Y\r\n", capture_output=True)
            text = done.stdout.decode("utf-8", "replace")
            self.assertEqual(done.returncode, 1, text)
            self.assertIn("（只检查）什么都没有安装", text)
            self.assertNotIn("缺 Python 3.12", text)
            self.assertNotIn("现在新建 Python 环境并安装", text)
            self.assertFalse((self.tmp / ".venv-lerobot").exists())

    @unittest.skipUnless(os.name == "nt", "setup.cmd")
    def test_empty_pc_is_told_everything_at_once(self):
        """No Python, no Git: both with their install commands, Python first, and no question about the 3 GB."""
        shutil.copy(bt.REPO / "setup.cmd", self.tmp)
        system32 = Path(os.environ["SystemRoot"]) / "System32"
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("PATH", "B601_PYTHON")} | {"PATH": str(system32)}
        done = subprocess.run([str(system32 / "cmd.exe"), "/c", str(self.tmp / "setup.cmd")], env=env, timeout=60,
                              stdin=subprocess.DEVNULL, capture_output=True)
        text = done.stdout.decode("utf-8", "replace")
        self.assertEqual(done.returncode, 1, text)
        self.assertLess(text.index("winget install -e --id Python.Python.3.12"), text.index("winget install -e --id Git.Git"))
        self.assertNotIn("3 GB", text)
        self.assertFalse((self.tmp / ".venv-lerobot").exists())

    def test_check_writes_nothing(self):
        before = {p for p in (bt.REPO / "rig").iterdir()}
        state_before = set(bt.STATE_DIR.rglob("*")) if bt.STATE_DIR.is_dir() else set()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            setup.main(["--check"])
        self.assertEqual({p for p in (bt.REPO / "rig").iterdir()}, before)
        self.assertEqual(set(bt.STATE_DIR.rglob("*")) if bt.STATE_DIR.is_dir() else set(), state_before)
        text = out.getvalue()
        for heading in ("[1] Python 库", "[2] 运行时", "[3] 机械臂", "[4] 相机", "[5] 机械臂标定", "[7] 写本机配置"):
            self.assertIn(heading, text)
        self.assertIn("不打开相机", text) if "    1. " in text and "    2. " in text else None


if __name__ == "__main__":
    unittest.main()
