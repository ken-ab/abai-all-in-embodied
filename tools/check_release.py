"""发布前检查整个仓库：链接、编码、文件类型、skill 头信息、敏感信息。只读。

  python tools/check_release.py
  python tools/check_release.py --denylist 仓库外面的词表.txt --final

--final 在正式公开之前用：README 里的 <账号> 还没换成真的也算问题。
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    sys.exit("需要 Python 3.11 或更新版本")

import argparse
import json
import re
import shutil
import subprocess
import tokenize
import unicodedata
from io import StringIO
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
TEXT = {".md", ".py", ".mjs", ".js", ".css", ".html", ".json", ".yaml", ".yml", ".csv", ".txt", ".svg", ".sh", ".cmd", ""}
VIDEOS = set()  # 允许进仓库的视频，一条一条列：必须是作者自己拍的，而且人看过画面
PYTHON_312 = "skills/abai-allin-lab/b601/"  # 机械臂平台固定用 3.12，其余的要能在 3.11 上跑
SKIP = {".git", "__pycache__", "node_modules", ".venv"}
SHARED = ("scripts/lib/common.mjs", "scripts/lib/checks.mjs", "scripts/package.json")  # abai-allin-study 和 abai-allin-video 各带一份，要一样
LINK = re.compile(r"(?<!\\)\]\(([^)\s]+?)(?:\s+\"[^\"]*\")?\)|(?:src|href)=\"([^\"]+)\"")


def files():
    for path in sorted(ROOT.rglob("*")):
        if path.is_file() and not SKIP & set(path.relative_to(ROOT).parts):
            yield path


def forgotten(problems):
    """在硬盘上、但没进 git 的文件。本机看着都在，别人下载会缺。"""
    git = shutil.which("git")
    if git is None or not (ROOT / ".git").exists():
        print("没找到 git，没查有没有漏提交的文件")
        return
    listed = subprocess.run([git, "-C", str(ROOT), "-c", "core.quotepath=false", "ls-files", "-z"], capture_output=True)
    tracked = set(listed.stdout.decode("utf-8").split("\0"))
    for path in files():
        relative = path.relative_to(ROOT).as_posix()
        if relative not in tracked and relative.split("/")[0] not in {"demo", "demo-out"}:
            problems.append(f"{relative}  没进 git，别人下载会缺")


def slug(heading):
    """GitHub 的标题锚点。"""
    text = re.sub(r"[`*_]|\[([^\]]*)\]\([^)]*\)", lambda m: m[1] or "", heading).strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def check_commands(path, text, problems):
    """文档里写的 python / node 脚本，在仓库或所在的 skill 里要找得到。"""
    home = next((p for p in path.parents if (p / "SKILL.md").is_file()), ROOT)
    for match in re.finditer(r"(?:python|node(?: --test)?)\s+(?:<skill 目录>/)?((?:skills|scripts|review|examples|tools|tests)/[\w./-]+\.(?:py|mjs))", text):
        if not (ROOT / match[1]).is_file() and not (home / match[1]).is_file():
            problems.append(f"{path.relative_to(ROOT)}:{text.count(chr(10), 0, match.start()) + 1}  命令里的脚本不存在：{match[1]}")


def check_python(path, text, problems):
    """承诺支持 3.11。3.12 起 f 字符串里能嵌同一种引号和反斜杠，本机不报错，别人的 3.11 直接跑不了。"""
    name = path.relative_to(ROOT)
    if sys.version_info < (3, 12) and name.as_posix().startswith(PYTHON_312):
        return
    try:
        compile(text, str(path), "exec")
    except SyntaxError as exc:
        problems.append(f"{name}:{exc.lineno}  语法错误：{exc.msg}")
        return
    if sys.version_info < (3, 12) or name.as_posix().startswith(PYTHON_312):
        return
    outer = []
    for token in tokenize.generate_tokens(StringIO(text).readline):
        kind = tokenize.tok_name[token.type]
        if kind == "FSTRING_START":
            quote = token.string.lstrip("rRfFbBuU")
            if outer and outer[-1] == quote:
                problems.append(f"{name}:{token.start[0]}  f 字符串里嵌了同一种引号，Python 3.11 跑不了")
            outer.append(quote)
        elif kind == "FSTRING_END":
            outer.pop()
        elif kind == "STRING" and outer and (outer[-1] in token.string or "\\" in token.string):
            problems.append(f"{name}:{token.start[0]}  f 字符串的花括号里用了同一种引号或反斜杠，Python 3.11 跑不了")


def check_links(path, text, problems):
    body = re.sub(r"```.*?```|~~~.*?~~~", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
    body = re.sub(r"`[^`\n]*`", "", body)
    for match in LINK.finditer(body):
        target = match[1] or match[2]
        line = body.count("\n", 0, match.start()) + 1
        if re.match(r"[a-z][a-z0-9+.-]*:", target) or target.startswith("../../actions") or "<" in target or "【" in target or "${" in target:
            continue
        if target.startswith("/") and path.suffix == ".html":
            continue  # 网页里的站内地址，由程序自己的服务提供
        name, _, anchor = unquote(target).partition("#")
        goal = (path.parent / name).resolve() if name else path
        if not goal.exists():
            problems.append(f"{path.relative_to(ROOT)}:{line}  链接指向不存在的文件：{target}")
        elif anchor and goal.suffix == ".md":
            heads = {slug(h) for h in re.findall(r"^#{1,6}\s+(.+?)\s*$", goal.read_text(encoding="utf-8"), re.M)}
            if anchor.lower() not in heads:
                problems.append(f"{path.relative_to(ROOT)}:{line}  找不到小标题：{target}")


def check_github(path, text, problems):
    """本地预览好好的、到 GitHub 上会显示坏的写法：公式和中文里的加粗。"""
    def bad(line, what):
        problems.append(f"{path.relative_to(ROOT)}:{line}  {what}")

    def side(char):
        return "空" if not char or char.isspace() else "标点" if unicodedata.category(char)[0] in "PS" else "字"

    fence = display = False
    for number, raw in enumerate(text.split("\n"), 1):
        body = re.sub(r"^\s*(?:> ?)*", "", raw)
        if body.startswith("```"):
            fence = not fence
        elif not fence and body.strip() == "$$":
            display = not display
        elif not fence:
            line = re.sub(r"(`+).+?\1", lambda m: "c" * len(m[0]), raw)
            spans = [] if display else list(re.finditer(r"(?<!\\)\$(?!\s)([^$]+?)(?<!\s)\$(?!\d)", line))
            for formula in [line] if display else [m[1] for m in spans]:
                if re.search(r"\\[^A-Za-z\s\\]|\\\\(?!$)", formula):
                    bad(number, r"公式里的 \, \; \! \| \{ 在 GitHub 上会丢掉反斜杠，换成 \thinspace \Vert \lbrace；\\ 只能放在行尾")
            for m in spans:
                if m.start() and line[m.start() - 1] not in " *":
                    bad(number, f"公式前面要有空格，GitHub 才认：{line[m.start() - 1]}{m[0]}")
            if display:
                continue
            line = re.sub(r"(?<!\\)\$[^$]+\$", lambda m: "$" + "m" * (len(m[0]) - 2) + "$", line)
            stars = [m.start() for m in re.finditer(r"(?<![*\\])\*\*(?!\*)", line)]
            for start, end in zip(stars[::2], stars[1::2]):
                opens = side(line[start + 2:start + 3]) == "字" or side(line[start - 1:start] if start else "") != "字"
                closes = side(line[end - 1]) == "字" or side(line[end + 2:end + 3]) != "字"
                if not (opens and closes):
                    bad(number, f"加粗的边上是标点又紧挨着字，GitHub 会露出星号，把标点挪到外面：{line[start:end + 3]}")

def check_skill(folder, problems):
    path = folder / "SKILL.md"
    text = path.read_text(encoding="utf-8")
    head = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not head:
        problems.append(f"{path.relative_to(ROOT)}  没有头信息")
        return
    fields = dict(line.split(": ", 1) for line in head[1].splitlines() if ": " in line)
    if fields.get("name") != folder.name or not re.fullmatch(r"[a-z0-9-]{1,64}", folder.name):
        problems.append(f"{path.relative_to(ROOT)}  name 要和文件夹同名，只用小写字母、数字、连字符")
    if not 1 <= len(fields.get("description", "")) <= 1024:
        problems.append(f"{path.relative_to(ROOT)}  description 有 {len(fields.get('description', ''))} 个字，要在 1–1024 之间")
    if set(fields) - {"name", "description", "license"}:
        problems.append(f"{path.relative_to(ROOT)}  头信息里有多余的字段：{set(fields) - {'name', 'description', 'license'}}")
    if not (folder / "LICENSE").is_file():
        problems.append(f"{folder.relative_to(ROOT)}  单独安装时没有 LICENSE")
    if len(list(folder.rglob("SKILL.md"))) != 1:
        problems.append(f"{folder.relative_to(ROOT)}  里面不止一个 SKILL.md，会被当成好几个 skill")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--denylist", type=Path, help="自己的敏感词表，放在仓库外面")
    parser.add_argument("--final", action="store_true", help="正式公开之前用")
    args = parser.parse_args()
    problems, total = [], 0
    for path in files():
        total += 1
        relative = path.relative_to(ROOT)
        if path.stat().st_size > 3_000_000:
            problems.append(f"{relative}  有 {path.stat().st_size / 1e6:.1f} MB，太大")
        if relative.as_posix() not in VIDEOS and path.suffix.lower() in {".ttf", ".otf", ".ttc", ".woff", ".woff2", ".pdf", ".mp4", ".mov", ".zip", ".pptx"}:
            problems.append(f"{relative}  不该放进仓库的文件类型")
        if path.suffix.lower() not in TEXT:
            continue
        raw = path.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            problems.append(f"{relative}  有 BOM")
        if path.suffix == ".cmd":
            if raw.count(b"\n") != raw.count(b"\r\n"):
                problems.append(f"{relative}  换行不是 CRLF，cmd 会跑错行")
        elif b"\r\n" in raw:
            problems.append(f"{relative}  换行不是 LF")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{relative}  不是 UTF-8")
            continue
        if path.suffix == ".py":
            check_python(path, text, problems)
        if path.suffix == ".json":
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                problems.append(f"{relative}  JSON 读不了：{exc}")
        if path.suffix in {".md", ".html"} and not path.name.endswith(".template.html"):
            check_links(path, text, problems)
            check_commands(path, text, problems)
        if path.suffix == ".md":
            check_github(path, text, problems)
        if args.final and "<账号>" in text and path != Path(__file__).resolve():
            problems.append(f"{relative}  还有没替换的 <账号>")
    for name in SHARED:
        pair = [ROOT / "skills" / skill / name for skill in ("abai-allin-study", "abai-allin-video")]
        if not all(p.is_file() for p in pair) or pair[0].read_bytes() != pair[1].read_bytes():
            problems.append(f"{name}  abai-allin-study 和 abai-allin-video 里的两份不一样，改了一边要拷到另一边")
    forgotten(problems)
    skills = sorted(p.parent for p in (ROOT / "skills").glob("*/SKILL.md"))
    for folder in skills:
        check_skill(folder, problems)
    scanner = ROOT / "tools" / "check_public.py"
    command = [sys.executable, "-X", "utf8", str(scanner), str(ROOT)] + (["--denylist", str(args.denylist)] if args.denylist else [])
    scan = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
    print(scan.stdout.strip())
    if scan.returncode:
        problems.append("敏感信息扫描有命中，见上面" if scan.returncode == 1 else f"敏感信息扫描没跑成：{scan.stderr.strip()[-200:]}")
    print(f"\n查了 {total} 个文件，{len(skills)} 个 skill")
    for problem in problems:
        print("· " + problem)
    print("没有问题" if not problems else f"{len(problems)} 处要看")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
