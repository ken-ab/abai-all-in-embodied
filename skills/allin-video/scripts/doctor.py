"""环境检查：看这台电脑缺什么，只检查，不安装、不改任何设置。

  python doctor.py
  python doctor.py --find              在这台电脑上找别处已经装好的转写库和 Playwright，找到就直接用那个 Python
  python doctor.py --find D:/项目       再加几个要找的文件夹
"""
from __future__ import annotations

import sys

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

VERSION = ".".join(map(str, sys.version_info[:3]))
if sys.version_info < (3, 11):
    sys.exit(f"[缺] Python {VERSION}，需要 3.11 或更新。Mac：brew install python@3.12；Windows：winget install Python.Python.3.12\n"
             "装好以后换成新的 Python 再跑一次（Windows 用 py -3.12，Mac 用 python3.12）。")

import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import find_tool


def has(module):
    return importlib.util.find_spec(module) is not None


def output(*command):
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout


SKIP = {"node_modules", ".git", "Windows", "$Recycle.Bin", "System Volume Information", "Library", "Temp", "INetCache", "Packages"}


def installed_elsewhere(roots, names, depth=9):
    """在别的虚拟环境里找包。返回 {包名: [能用的 python]}。只看文件夹名，不进大目录。"""
    found = {name: [] for name in names}
    stack = [(Path(root), 0) for root in roots if Path(root).is_dir()]
    while stack:
        folder, level = stack.pop()
        try:
            children = [entry for entry in os.scandir(folder) if entry.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        for entry in children:
            if entry.name == "site-packages":
                for name in names:
                    if (Path(entry.path) / name).is_dir():
                        base = Path(entry.path).parents[1] if os.name == "nt" else Path(entry.path).parents[2]
                        for python in (base / "Scripts/python.exe", base / "python.exe", base / "bin/python3", base / "bin/python"):
                            if python.is_file():
                                found[name].append(str(python))
                                break
            elif level < depth and entry.name not in SKIP:
                stack.append((Path(entry.path), level + 1))
    return found


def works(python, module):
    return subprocess.run([python, "-c", f"import {module}"], capture_output=True).returncode == 0


def deck_lacks():
    """讲解 PPT（deck_build.mjs）还缺什么。它用 Node.js 跑，和别的脚本不是一套。"""
    node = shutil.which("node")
    if not node:
        return ["Node.js"]
    lib = (Path(__file__).resolve().parent / "lib/common.mjs").as_uri()
    names = json.dumps(["katex", "playwright", "pptxgenjs", "sharp"])
    code = f"const {{ findPackage }} = await import({json.dumps(lib)}); console.log(JSON.stringify({names}.filter((n) => !findPackage(n))));"
    try:
        return json.loads(output(node, "--input-type=module", "-e", code))
    except json.JSONDecodeError:
        return ["Node.js 20.9 以上"]


def browser():
    candidates = {
        "win32": [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe", r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
                  r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"],
        "darwin": ["/Applications/Microsoft Edge.app", "/Applications/Google Chrome.app"],
    }.get(sys.platform, [])
    for path in candidates:
        if Path(os.path.expandvars(path)).exists():
            return Path(path).stem
    for name in ("google-chrome", "microsoft-edge", "chromium"):
        if shutil.which(name):
            return name
    return None


def main():
    rows, missing, later = [("有", f"Python {VERSION}", sys.executable)], False, []
    mac, apple = sys.platform == "darwin", sys.platform == "darwin" and platform.machine() == "arm64"
    ffmpeg, ffprobe = find_tool("ffmpeg"), find_tool("ffprobe")
    install = "brew install ffmpeg-full" if mac else "winget install Gyan.FFmpeg，装完重开终端" if os.name == "nt" else "用系统的包管理器装 ffmpeg"
    if ffmpeg and ffprobe:
        version = re.search(r"ffmpeg version (\S+)", output(ffmpeg, "-version"))
        rows.append(("有", f"FFmpeg {version[1] if version else ''}", ffmpeg))
        encoders, filters = output(ffmpeg, "-hide_banner", "-encoders"), output(ffmpeg, "-hide_banner", "-filters")
        if "libx264" not in encoders:
            rows.append(("缺", "FFmpeg 里没有 libx264，出不了 MP4", f"换一个完整版：{install}"))
            missing = True
        if not re.search(r"\bass\b", filters):
            rows.append(("缺", "FFmpeg 里没有 ass 滤镜，compose.py 烧不了字幕", f"装完整版：{install}" + ("。装好不用配路径，脚本会自己找到" if mac else "")))
            missing = True
    else:
        rows.append(("缺", "FFmpeg / FFprobe", install))
        missing = True
    if has("playwright"):
        found = browser()
        rows.append(("有", "Playwright", f"浏览器：{found}" if found else "没看到 Edge 或 Chrome，运行 python -m playwright install chromium"))
    else:
        rows.append(("没有", "Playwright：出图卡、动画、网页排的封面要用", "python -m pip install playwright"))
        later.append("出图卡（render_overlay.py）")
    if has("mlx_whisper") or has("faster_whisper"):
        rows.append(("有", "语音转写：" + ("mlx-whisper" if has("mlx_whisper") else "faster-whisper"), "第一次用会下载模型"))
    else:
        rows.append(("没有", "语音转写：出字幕、找剪点、粗剪后核对都要用", "python -m pip install " + ("mlx-whisper" if apple else "faster-whisper")))
        later.append("转写和核对（transcribe.py）")
    lacks = deck_lacks()
    if lacks:
        rows.append(("没有", f"讲解 PPT 的依赖（不做讲解 PPT 就不用管）：{'、'.join(lacks)}", "装法在 references/讲解PPT与讲稿.md 第 3 节"))
    else:
        rows.append(("有", "讲解 PPT 的依赖", "Node.js 和 npm 包"))
    width = max(len(a) for a, _, _ in rows)
    for state, name, note in rows:
        print(f"[{state}]" + "　" * (width - len(state)) + f" {name}" + (f"  —  {note}" if note else ""))
    if missing:
        print("\n必需的缺了，先装上。")
    else:
        print("\n用这个 Python 能跑：粗剪、合成、声音、自检、手机预览。"
              + (f"\n还跑不了：{'、'.join(later)}。" if later else "剪竖屏口播的全都能跑。" if lacks else "全都能跑。"))
    if later and "--find" not in sys.argv:
        print("先看看这台电脑别处装没装过：python doctor.py --find。每个脚本可以用不同的 Python 跑，不用装在一起。")
    if "--find" in sys.argv:
        roots = [Path.home(), *(Path(x) for x in sys.argv[sys.argv.index("--find") + 1:])]
        print(f"\n在 {'、'.join(map(str, roots))} 里找，要一两分钟……", flush=True)
        for name, pythons in installed_elsewhere(roots, ("faster_whisper", "mlx_whisper", "playwright")).items():
            good = [p for p in dict.fromkeys(pythons) if works(p, name)]
            if good:
                print(f"{name}：" + "、".join(good))
            elif name != "mlx_whisper" or apple:
                print(f"{name}：没找到能用的")
        print("找到的路径记进项目的 series.yaml，下期直接用。")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
