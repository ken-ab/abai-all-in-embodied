import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import install_platform as ip


class InstallPlatform(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.source, self.target = self.root / "skill" / "b601", self.root / "我的 b601"
        for name, text in {"setup.cmd": "@echo off\necho 1\n", "platform/a.py": "a = 1\n", "platform/old.py": "old\n",
                           "platform/x.sh": "#!/bin/bash\r\necho 1\r\n", "tasks/tissue-pick/task.yaml": "grip: 1\n",
                           "platform/__pycache__/a.pyc": "x", "rig/example.yaml": "x: 1\n"}.items():
            self.put(self.source / name, text)
        patcher = patch.object(ip, "SOURCE", self.source)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def put(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ip.main([str(self.target), *args])
        return code, out.getvalue() + err.getvalue()

    def test_first_install(self):
        code, text = self.run_main()
        self.assertEqual(code, 0, text)
        self.assertIn("setup.cmd", text)
        self.assertEqual((self.target / "setup.cmd").read_bytes(), b"@echo off\r\necho 1\r\n")
        self.assertEqual((self.target / "platform/x.sh").read_bytes(), b"#!/bin/bash\necho 1\n")
        self.assertFalse((self.target / "platform/__pycache__").exists())
        self.assertIn("已经是这一版", self.run_main()[1])

    def test_check_writes_nothing(self):
        self.assertIn("会装上", self.run_main("--check")[1])
        self.assertFalse(self.target.exists())

    def test_update_keeps_what_belongs_to_the_user(self):
        self.run_main()
        mine = {"rig/local.yaml": "mine", "state/python.txt": "py", "tasks/my-task/task.yaml": "mine", "tasks/tissue-pick/task.yaml": "grip: 2\n"}
        for name, text in mine.items():
            self.put(self.target / name, text)
        self.put(self.target / "platform/a.py", "a = 1  # 我改的\n")
        self.put(self.source / "platform/a.py", "a = 2\n")
        self.put(self.source / "tasks/tissue-pick/task.yaml", "grip: 3\n")
        self.put(self.source / "platform/new.py", "new\n")
        (self.source / "platform/old.py").unlink()

        before = {path: path.read_bytes() for path in self.target.rglob("*") if path.is_file()}
        self.assertIn("platform/old.py", self.run_main("--check")[1])
        self.assertEqual(before, {path: path.read_bytes() for path in self.target.rglob("*") if path.is_file()})

        code, text = self.run_main()
        self.assertEqual(code, 0, text)
        for name, content in mine.items():
            self.assertEqual((self.target / name).read_bytes().decode(), content, name)
        self.assertEqual((self.target / "platform/a.py").read_text(encoding="utf-8"), "a = 2\n")
        self.assertTrue((self.target / "platform/new.py").is_file())
        self.assertFalse((self.target / "platform/old.py").exists())
        kept, = (self.target / "state/backup").iterdir()
        self.assertEqual(sorted(path.relative_to(kept).as_posix() for path in kept.rglob("*") if path.is_file()), ["platform/a.py", "platform/old.py"])
        self.assertIn("我改的", (kept / "platform/a.py").read_text(encoding="utf-8"))

    def test_unmodified_files_are_replaced_without_a_backup(self):
        self.run_main()
        self.put(self.source / "platform/a.py", "a = 2\n")
        self.run_main()
        self.assertEqual((self.target / "platform/a.py").read_text(encoding="utf-8"), "a = 2\n")
        self.assertFalse((self.target / "state/backup").exists())

    def test_refusals(self):
        self.put(self.target / "论文.docx", "x")
        self.assertEqual(self.run_main()[0], 1)
        self.assertEqual([path.name for path in self.target.iterdir()], ["论文.docx"])
        self.target = self.root / "a&b"
        self.assertEqual(self.run_main()[0], 1)
        self.target = self.source.parent / "here"
        self.assertEqual(self.run_main()[0], 1)

    def test_the_real_package(self):
        with patch.object(ip, "SOURCE", Path(ip.__file__).resolve().parents[1] / "b601"):
            files = ip.package()
            self.assertEqual(ip.main([str(self.target)]), 0)
        for name in ("README.md", "docs/安全.md", "platform/rebot_follow.py", "platform/rebot-follow.cmd", "docs/接入推理服务.md",
                     "tasks/_template/task.yaml", "tasks/tissue-pick/task.yaml", "rig/example.yaml", ".gitignore"):
            self.assertIn(name, files)
        self.assertNotIn("rig/local.yaml", files)
        self.assertEqual([name for name in files if name.startswith("training/")], [])   # 平台不带训练代码
        manifest = json.loads((self.target / ip.MANIFEST).read_text(encoding="utf-8"))["files"]
        self.assertEqual(set(manifest), set(files))


if __name__ == "__main__":
    unittest.main()
