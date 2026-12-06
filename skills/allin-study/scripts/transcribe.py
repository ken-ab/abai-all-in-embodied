#!/usr/bin/env python3
"""把录播、讲座的音频或视频转成带时间的文字，给整理录播用。

用法：
    python transcribe.py 录播.mp4 --out 原稿.txt --terms 术语表.txt

术语表一行一条：
    RL Token            只写正确写法，用来提示模型
    IL token => RL Token    左边是常听错的，转完自动换成右边，并统计换了几处

需要 Python 3.11+、ffmpeg，以及下面两个库里的一个：
    Windows / Linux / Intel Mac：python -m pip install faster-whisper
    Apple 芯片的 Mac：           python -m pip install mlx-whisper
第一次跑会下载模型。转出来的是机器转写，没逐字校听，别当成定稿。
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
import types
from pathlib import Path


class UserError(Exception):
    """只打印中文说明的错误。"""


def load_terms(path: Path | None) -> tuple[list[str], list[tuple[str, str]]]:
    words: list[str] = []
    fixes: list[tuple[str, str]] = []
    if path:
        if not path.is_file():
            raise UserError(f"找不到术语表：{path}")
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=>" in line:
                wrong, right = (s.strip() for s in line.split("=>", 1))
                fixes.append((wrong, right))
                line = right
            if line not in words:
                words.append(line)
    return words, fixes


def decode(media: Path, ffmpeg: str):
    import numpy as np

    cmd = [ffmpeg, "-nostdin", "-v", "error", "-i", str(media), "-vn", "-f", "f32le", "-ac", "1", "-ar", "16000", "-"]
    done = subprocess.run(cmd, capture_output=True)
    if done.returncode or not done.stdout:
        raise UserError("ffmpeg 读不了这个文件：" + done.stderr.decode("utf-8", "replace").strip()[-300:])
    return np.frombuffer(done.stdout, np.float32)


def run_faster(audio, model: str, prompt: str):
    # faster-whisper 会导入 PyAV 来解码。音频已经用 ffmpeg 解好了，这里用空模块顶掉，避开部分 Windows 上 PyAV 导入就崩的问题
    sys.modules.setdefault("av", types.ModuleType("av"))
    from faster_whisper import WhisperModel

    engine = WhisperModel(model, device="cpu", compute_type="int8")
    segments, _ = engine.transcribe(audio, language="zh", vad_filter=True, initial_prompt=prompt)
    for s in segments:
        yield s.start, s.text


def run_mlx(audio, model: str, prompt: str):
    import mlx_whisper

    repo = model if "/" in model else f"mlx-community/whisper-{model}"
    for s in mlx_whisper.transcribe(audio, path_or_hf_repo=repo, language="zh", initial_prompt=prompt)["segments"]:
        yield s["start"], s["text"]


def find_ffmpeg(name: str) -> str | None:
    """先看 PATH，再看 Homebrew 的 ffmpeg-full 和 WinGet 的安装位置，这两处装好后不一定在 PATH 里。"""
    found = shutil.which(name)
    if found or name != "ffmpeg":
        return found
    places = [Path(prefix) / "opt/ffmpeg-full/bin/ffmpeg" for prefix in ("/opt/homebrew", "/usr/local")]
    if os.environ.get("LOCALAPPDATA"):
        places += sorted((Path(os.environ["LOCALAPPDATA"]) / "Microsoft/WinGet/Packages").glob("Gyan.FFmpeg*/*/bin/ffmpeg.exe"))
    return next((str(place) for place in places if place.is_file()), None)


def main() -> int:
    ap = argparse.ArgumentParser(description="录播转文字")
    ap.add_argument("media", type=Path, help="音频或视频")
    ap.add_argument("--out", type=Path, help="输出的 txt，默认放在素材旁边")
    ap.add_argument("--terms", type=Path, help="术语表")
    ap.add_argument("--model", help="模型名或本地模型目录。默认 faster-whisper 用 small，mlx 用 large-v3-turbo")
    ap.add_argument("--force", action="store_true", help="覆盖已有的文稿")
    ap.add_argument("--ffmpeg", default="ffmpeg", help="ffmpeg 的路径，默认从 PATH 找")
    args = ap.parse_args()

    if not args.media.is_file():
        raise UserError(f"找不到文件：{args.media}")
    ffmpeg = find_ffmpeg(args.ffmpeg)
    if not ffmpeg:
        raise UserError("没找到 ffmpeg。Mac：brew install ffmpeg；Windows：winget install Gyan.FFmpeg；装好后用 --ffmpeg 也能直接指定路径。")
    apple = platform.system() == "Darwin" and platform.machine() == "arm64"
    has = {name: importlib.util.find_spec(name) is not None for name in ("mlx_whisper", "faster_whisper")}
    if apple and has["mlx_whisper"]:
        engine, model = run_mlx, args.model or "large-v3-turbo"
    elif has["faster_whisper"]:
        engine, model = run_faster, args.model or "small"
    else:
        raise UserError("没装转写库。" + ("python -m pip install mlx-whisper" if apple else "python -m pip install faster-whisper"))

    out = args.out or args.media.with_suffix(".txt")
    if out.exists() and not args.force:
        raise UserError(f"{out} 已经有了，可能校过。换个 --out，或者加 --force 覆盖。")
    words, fixes = load_terms(args.terms)
    prompt = "以下是普通话的句子。" + ("，".join(words) + "。" if words else "")
    audio = decode(args.media, ffmpeg)
    out.parent.mkdir(parents=True, exist_ok=True)
    counts = dict.fromkeys((w for w, _ in fixes), 0)
    n = 0
    draft = out.with_name(out.name + ".转写中")  # 全部转完才换成正式文件名
    with draft.open("w", encoding="utf-8", newline="\n") as f:
        f.write(f"# 机器转写，没逐字校听。来源：{args.media.name}，模型：{model}\n")
        for start, text in engine(audio, model, prompt):
            for wrong, right in fixes:
                counts[wrong] += text.count(wrong)
                text = text.replace(wrong, right)
            f.write(f"[{int(start // 60):02d}:{start % 60:04.1f}] {text.strip()}\n")
            f.flush()
            n += 1
    draft.replace(out)
    print(f"转好了：{out}（{len(audio) / 16000:.0f} 秒，{n} 句）")
    for wrong, c in counts.items():
        if c:
            print(f"  替换 {c} 处：{wrong}")
    return 0


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        sys.exit("需要 Python 3.11 或更新的版本，现在是 " + sys.version.split()[0])
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        sys.exit(main())
    except UserError as err:
        print(f"出错了：{err}", file=sys.stderr)
        sys.exit(1)
