"""Offline tests for this PC's own programs on the capture page (rig extra_programs, rig/example.yaml).

    python -X utf8 -m unittest test_b601_extra_programs -v

No camera, no arm: the launcher test runs a stand-in script that only writes what it was given.
"""

import b601_testenv  # noqa: F401  (first: sample rig, task and calibration instead of this PC's)

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import yaml

import b601_task as bt
import b601_web_console as wc

OPTIONS = [{"label": "空跑，不上力", "args": ["--mode", "eval", "--dry-run"]}, {"label": "正式", "args": "--mode eval"}]


def rig_with(extra, folder):
    data = yaml.safe_load((b601_testenv.TESTDATA / "rig.yaml").read_text(encoding="utf-8"))
    data["extra_programs"] = extra
    path = Path(folder) / "rig.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return bt.load_rig(str(path))


class RigFile(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="b601-extra-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))

    def test_none_unless_configured(self):
        self.assertEqual(bt.load_rig().extra_programs(), [])
        self.assertEqual((wc.EXTRA, wc.extra_choices()), ({}, []))

    def test_read(self):
        rig = rig_with([{"name": "我的实验", "script": "lab/run.py", "options": OPTIONS}], self.folder)
        [entry] = rig.extra_programs()
        self.assertEqual(entry["name"], "我的实验")
        self.assertEqual(entry["script"], (Path(self.folder) / "lab" / "run.py").resolve())   # relative to the rig file
        self.assertEqual(entry["options"], [("空跑，不上力", ["--mode", "eval", "--dry-run"]), ("正式", ["--mode", "eval"])])

    def test_refused(self):
        good = {"name": "我的实验", "script": "run.py", "options": OPTIONS}
        cases = {
            "args 只能": dict(good, options=[{"label": "x", "args": ["--a", "b&calc"]}]),
            "args 只能 ": dict(good, options=[{"label": "x", "args": ["two words"]}]),
            ".py": dict(good, script="run.cmd"),
            "不能有": dict(good, script='D:/a"b/run.py'),
            "options": dict(good, options=[]),
            "label": dict(good, options=[{"args": []}]),
            "name": dict(good, name=" "),
        }
        for words, entry in cases.items():
            with self.subTest(words), self.assertRaises(bt.ConfigError) as caught:
                rig_with([entry], tempfile.mkdtemp(dir=self.folder)).extra_programs()
            self.assertIn(words.strip(), str(caught.exception))

    def test_not_named_like_the_platform_programs(self):
        rig = rig_with([{"name": "rollout", "script": "run.py", "options": OPTIONS}], self.folder)
        with self.assertRaises(bt.ConfigError):
            wc.extra_programs(rig)

    def test_choice_named_after_what_it_runs(self):
        """A remembered selection must not land on another option after the rig file is edited."""
        script = str(Path(self.folder) / "run.py")
        first = wc.extra_programs(rig_with([{"name": "我的实验", "script": script, "options": OPTIONS}], self.folder))
        again = wc.extra_programs(rig_with([{"name": "我的实验", "script": script, "options": OPTIONS[::-1]}],
                                           tempfile.mkdtemp(dir=self.folder)))
        self.assertEqual(len(first), 2)
        self.assertEqual({v: c[2:] for v, c in first.items()}, {v: c[2:] for v, c in again.items()})
        changed = wc.extra_programs(rig_with([{"name": "我的实验", "script": script,
                                               "options": [{"label": "空跑，不上力", "args": ["--mode", "eval"]}]}],
                                             tempfile.mkdtemp(dir=self.folder)))
        self.assertFalse(set(changed) & set(first))


class Start(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="b601-extra-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
        self.script = self.folder / "实验 程序" / "run.py"
        self.script.parent.mkdir()
        self.script.write_text("", encoding="utf-8")
        choices = wc.extra_programs(rig_with([{"name": "我的实验", "script": str(self.script), "options": OPTIONS}],
                                             self.folder))
        self.choice = next(v for v, c in choices.items() if c[2] == "正式")
        for patch in (mock.patch.dict(wc.EXTRA, choices, clear=True),
                      mock.patch.object(wc.Console, "_call", return_value={"mode": "offline"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.popen = mock.patch.object(wc.subprocess, "Popen").start()
        self.addCleanup(mock.patch.stopall)

    def test_own_console_window(self):
        wc.Console().start(self.choice)
        (argv,), kwargs = self.popen.call_args
        self.assertEqual(argv, ["cmd.exe", "/c", str(wc.HERE / "extra-program.cmd")])
        self.assertEqual(kwargs["cwd"], self.script.parent.resolve())
        self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NEW_CONSOLE)
        env = kwargs["env"]
        self.assertEqual((env["B601_EXTRA_SCRIPT"], env["B601_EXTRA_ARGS"], env["B601_PLATFORM"]),
                         (str(self.script.resolve()), "--mode eval", str(wc.HERE)))
        self.assertEqual(env["B601_TASK"], os.environ.get("B601_TASK", wc.TASK.name))   # the page's task
        self.assertIn("B601_WEB_PARENT", env)

    def test_missing_script(self):
        self.script.unlink()
        with self.assertRaises(ValueError) as caught:
            wc.Console().start(self.choice)
        self.assertIn("找不到", str(caught.exception))
        self.popen.assert_not_called()

    def test_unknown_choice(self):
        with self.assertRaises(ValueError):
            wc.Console().start("extra-000000000000")
        self.popen.assert_not_called()

    def test_platform_programs_unchanged(self):
        wc.Console().start("rollout-dry")
        (argv,), kwargs = self.popen.call_args
        self.assertEqual((argv[-1], kwargs["cwd"]), (str(wc.HERE / "rollout-dry.cmd"), wc.HERE))
        self.assertNotIn("B601_EXTRA_SCRIPT", kwargs["env"])


class Mirror(unittest.TestCase):
    def test_takeover_keys(self):
        """An extra program built on b601_rollout.py prints its prompts: the page offers the same keys."""
        rows = ["人工接管中：按 H 交回，空格张开、A 合拢夹爪，Q 结束，Esc 急停"]
        self.assertEqual(wc.collector_state("我的实验", rows)[2], wc.collector_state("rollout", rows)[2])
        self.assertTrue({"space", "a"} <= wc.collector_state("我的实验", rows)[2])
        self.assertFalse({"space", "a"} & wc.collector_state("follow", rows)[2])

    @unittest.skipUnless(os.name == "nt", "cmd.exe launcher")
    def test_launcher(self):
        """extra-program.cmd hands over the script and its arguments (a path with spaces and Chinese), and the page
        recognises the running script by the path it was given."""
        folder = Path(tempfile.mkdtemp(prefix="b601-extra-")) / "我的 实验"
        self.addCleanup(lambda: __import__("shutil").rmtree(folder.parent, ignore_errors=True))
        folder.mkdir()
        script, out = folder / "run.py", folder / "out.json"
        script.write_text("import json, os, sys, time\n"
                          "time.sleep(3)\n"
                          "open(os.environ['B601_TEST_OUT'], 'w', encoding='utf-8').write(json.dumps("
                          "{'argv': sys.argv[1:], 'cwd': os.getcwd(), 'platform': os.environ.get('B601_PLATFORM')}))\n",
                          encoding="utf-8")
        env = dict(os.environ, B601_PYTHON=sys.executable, B601_EXTRA_SCRIPT=str(script.resolve()),
                   B601_EXTRA_ARGS="--mode eval --dry-run", B601_PLATFORM=str(wc.HERE), B601_TEST_OUT=str(out))
        launcher = subprocess.Popen(["cmd.exe", "/c", str(wc.HERE / wc.EXTRA_LAUNCHER)], cwd=folder, env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        found, deadline = None, time.monotonic() + 15
        with mock.patch.dict(wc.COLLECTOR_SCRIPTS, {str(script.resolve()).casefold(): "我的实验"}):
            while found is None and time.monotonic() < deadline and launcher.poll() is None:
                actor = wc.collector()
                found = actor if actor and actor[1] == "我的实验" else None
                time.sleep(0.2)
        output = launcher.communicate(timeout=30)[0].decode("utf-8", "replace")
        self.assertIsNotNone(found, output)
        result = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(result["argv"], ["--mode", "eval", "--dry-run"])
        self.assertTrue(os.path.samefile(result["cwd"], folder))
        self.assertEqual(result["platform"], str(wc.HERE))
        self.assertIn("Press any key to close", output)


if __name__ == "__main__":
    unittest.main()
