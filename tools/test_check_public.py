"""check_public.py 的测试。在仓库根目录运行：python -m unittest discover tools

样例里的敏感值都是现拼的假值，拆开写是为了不让这个文件自己被扫出来。
"""

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "check_public.py"
sys.path.insert(0, str(SCRIPT.parent))

import check_public as cp  # noqa: E402

AT = "@"
FAKE = {
    "IP 地址": ".".join(["8", "8", "4", "4"]),
    "SSH 命令": "ssh " + "root" + AT + "gpu.somewhere.cn",
    "SSH 端口": "ssh mybox " + "-p " + "23456",
    "SSH 端口转发": "ssh -N " + "-L " + "9100:127.0.0.1:9200 mybox",
    "SSH 配置": "  HostName " + "gpu.somewhere.cn",
    "服务器地址": '    "host": "' + 'gpu.somewhere.cn",',
    "邮箱": "zhangsan" + AT + "somewhere.cn",
    "手机号": "139" + "1234" + "5678",
    "token 或密码（GitHub）": "ghp_" + "a1B2" * 9,
    "token 或密码（Hugging Face）": "hf_" + "a1B2" * 8,
    "token 或密码（API 密钥）": "sk-" + "a1B2" * 8,
    "token 或密码（赋值）": "password" + ' = "' + "hunter2hunter2" + '"',
    "含用户名的本机路径": "C:" + "\\Users\\" + "zhangsan\\Desktop",
    "私有链接（飞书 / Lark）": "https://abc" + ".feishu" + ".cn/docx/AbCdEf",
    "私有链接（和 AI 的对话）": "https://chatgpt" + ".com/share/" + "abc-123",
    "硬件标识（USB 实例）": "USB\\" + "VID_" + "1234&PID_" + "5678\\6&ABCDEF&0&1",
    "硬件标识（MAC 地址）": ":".join(["00", "1a", "2b", "3c", "4d", "5e"]),
}


def categories(text, words=()):
    return {hit.category for hit in cp.scan_text(text, words)}


def run_main(*arguments):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cp.main([str(item) for item in arguments])
    return code, out.getvalue(), err.getvalue()


class RuleTests(unittest.TestCase):
    def test_every_category_is_found(self):
        for category, text in FAKE.items():
            with self.subTest(category=category):
                self.assertIn(category, categories(text))

    def test_found_right_after_chinese_text(self):
        self.assertIn("手机号", categories("电话" + FAKE["手机号"] + "，晚上打"))
        self.assertIn("SSH 命令", categories("用" + FAKE["SSH 命令"] + "登录"))
        self.assertIn("IP 地址", categories("服务器是" + FAKE["IP 地址"]))

    def test_server_addresses_in_configs_scripts_and_logs(self):
        host = "gpu." + "somewhere.cn"
        for text, category in (
            ("$SshHost -eq '" + host + "' -and $SshPort -eq " + "23456", "SSH 配置"),
            ("start.ps1 -SshHost " + host + " -SshPort " + "23456", "SSH 配置"),
            ("ssh_host: " + host, "SSH 配置"),
            ("Connection to " + host + " closed by remote host.", "服务器地址"),
            ("ws://" + host + ":23456/policy", "服务器地址"),
        ):
            with self.subTest(text=text):
                self.assertIn(category, categories(text))

    def test_other_path_styles(self):
        for text in ("/Users/" + "zhangsan/code", "/home/" + "zhangsan/data", "c:/users/" + "zhangsan/x",
                     '"C:' + "\\\\Users\\\\" + 'zhangsan\\\\x"'):
            with self.subTest(text=text):
                self.assertIn("含用户名的本机路径", categories(text))

    def test_placeholders_and_public_things_are_ignored(self):
        for text in (
            "127.0.0.1:9200 和 0.0.0.0", "192.0.2.10", "版本 v1.2.3.4", "pkg==1.2.3.4", "2026-11-28 10:20:30",
            "ssh <用户名>@<服务器>", "ssh user@host", "git clone git@github.com:org/repo.git",
            "name@example.com", "noreply@service.com", "icon@2x.png",
            "C:\\Users\\<用户名>\\Desktop", "C:\\Users\\Public\\x", "%USERPROFILE%\\x", "/home/user/x",
            "password = os.environ['X']", "token = <你的 token>", "token = make_token_value(24)", "api_key: ${API_KEY}",
            "https://arxiv.org/abs/2511.14759", "https://github.com/huggingface/lerobot",
            "http://127.0.0.1:9200/capture", "http://localhost:3000", '"host": "127.0.0.1"', '"host": ""',
            "https://wiki.seeedstudio.com:443/x", "$SshPort = 22", "ssh_host: <服务器别名>",
            "1700000000000000000", "std::vector<a::b>",
        ):
            with self.subTest(text=text):
                self.assertEqual(categories(text), set())

    def test_wordlist_is_case_insensitive_and_never_kept(self):
        hits = cp.scan_text("在 SomeSchool 做的实验", [(3, "someschool")])
        self.assertEqual([(hit.category, hit.value) for hit in hits], [("自定义词表第 3 行", None)])


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "to-publish"
        self.root.mkdir()

    def write(self, name, text, encoding="utf-8"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode(encoding))
        return path

    def test_clean_tree_returns_zero(self):
        self.write("a.md", "螺栓插孔，每批 20 条。\n")
        code, out, _ = run_main(self.root)
        self.assertEqual(code, 0)
        self.assertIn("命中 0 处", out)

    def test_hit_returns_one_with_file_and_line_but_not_the_value(self):
        self.write("notes/log.md", "第一行\n" + "\n".join(FAKE.values()) + "\n")
        code, out, _ = run_main(self.root)
        self.assertEqual(code, 1)
        self.assertIn("notes/log.md:2", out)
        for category, value in FAKE.items():
            with self.subTest(category=category):
                self.assertIn(category, out)
                self.assertNotIn(value.strip(), out)
        for secret in ("zhangsan", "somewhere", "hunter2", FAKE["手机号"][3:], "23456"):
            self.assertNotIn(secret, out)

    def test_denylist_word_is_not_echoed(self):
        self.write("a.md", "感谢 某某某 的帮助\n")
        words = self.base / "words.txt"
        words.write_text("# 人名\n某某某\n", encoding="utf-8")
        code, out, _ = run_main(self.root, "--denylist", words)
        self.assertEqual(code, 1)
        self.assertIn("a.md:1  自定义词表第 2 行", out)
        self.assertNotIn("某某某", out)

    def test_denylist_inside_the_tree_is_refused(self):
        words = self.write("words.txt", "某某某\n")
        code, out, _ = run_main(self.root, "--denylist", words)
        self.assertEqual(code, 1)
        self.assertIn("挪到外面", out)

    def test_sensitive_file_name_is_masked(self):
        self.write(FAKE["手机号"] + ".md", "没有别的\n")
        code, out, _ = run_main(self.root)
        self.assertEqual(code, 1)
        self.assertIn("***.md:文件名", out)
        self.assertNotIn(FAKE["手机号"], out)

    def test_gbk_text_is_read_and_binary_is_listed(self):
        self.write("gbk.txt", "邮箱：" + FAKE["邮箱"], "gb18030")
        (self.root / "clip.mp4").write_bytes(b"\0\1\2" * 10)
        code, out, _ = run_main(self.root)
        self.assertEqual(code, 1)
        self.assertIn("gbk.txt:1", out)
        self.assertIn("clip.mp4（二进制）", out)

    def test_git_folder_is_skipped_and_said_so(self):
        self.write(".git/config", FAKE["邮箱"])
        code, out, _ = run_main(self.root)
        self.assertEqual(code, 0)
        self.assertIn("没进这些目录：.git", out)

    def test_missing_folder_and_wordlist_return_two(self):
        self.assertEqual(run_main(self.base / "nope")[0], 2)
        self.assertEqual(run_main(self.root, "--denylist", self.base / "nope.txt")[0], 2)

    def test_command_line_help(self):
        done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--help"], capture_output=True, check=False)
        self.assertEqual(done.returncode, 0)
        self.assertIn("--denylist", done.stdout.decode("utf-8"))


class SelfCheck(unittest.TestCase):
    def test_this_skill_is_clean(self):
        found, _, _, count = cp.scan_tree(SCRIPT.parents[1])
        self.assertGreater(count, 0)
        self.assertEqual([(path, line, hit.category) for path, line, hit in found], [])


if __name__ == "__main__":
    unittest.main()
