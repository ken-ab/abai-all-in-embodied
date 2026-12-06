"""各脚本共用：版本检查、找 FFmpeg、跑命令、读视频信息。"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    sys.exit("需要 Python 3.11 或更新版本，当前是 "
             + ".".join(map(str, sys.version_info[:3]))
             + "。Mac：brew install python@3.12；Windows：winget install Python.Python.3.12")

import functools
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

INSTALL_FFMPEG = ("没找到 {name}。Mac：brew install ffmpeg-full；Windows：winget install Gyan.FFmpeg，装完重开终端。"
                  "已经装在别处时，把它所在的文件夹写进环境变量 ALLIN_FFMPEG_DIR。")


class ToolError(RuntimeError):
    """给用户看的中文报错，不带堆栈。"""


def use_utf8_output():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def find_tool(name):
    """依次找：ALLIN_FFMPEG_DIR、Homebrew 的 ffmpeg-full、PATH、WinGet 的安装目录。找不到返回 None。

    Homebrew 的普通 ffmpeg 不带字幕功能，ffmpeg-full 装好后又不进 PATH，所以 Mac 上先看它在不在。"""
    exe = name + (".exe" if os.name == "nt" else "")
    folder = os.environ.get("ALLIN_FFMPEG_DIR")
    if folder and (Path(folder) / exe).is_file():
        return str(Path(folder) / exe)
    if sys.platform == "darwin":
        for prefix in ("/opt/homebrew", "/usr/local"):
            full = Path(prefix) / "opt" / "ffmpeg-full" / "bin" / name
            if full.is_file():
                return str(full)
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        winget = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "WinGet"
        if (winget / "Links" / exe).is_file():
            return str(winget / "Links" / exe)
        hits = sorted((winget / "Packages").glob(f"Gyan.FFmpeg*/*/bin/{exe}"))
        if hits:
            return str(hits[-1])
    return None


def tool(name):
    path = find_tool(name)
    if path is None:
        raise ToolError(INSTALL_FFMPEG.format(name=name))
    return path


def run(name, *args, cwd=None):
    """跑 ffmpeg / ffprobe，失败时把最后几行原因带出来。"""
    try:
        return subprocess.run([tool(name), *map(str, args)], check=True, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", cwd=cwd)
    except subprocess.CalledProcessError as exc:
        raise ToolError(f"{name} 执行失败：\n{last_lines(exc.stderr)}") from exc


def last_lines(text, count=8):
    return "\n".join((text or "").strip().splitlines()[-count:])


@functools.cache
def ffmpeg_major():
    match = re.search(r"ffmpeg version n?(\d+)", run("ffmpeg", "-version").stdout)
    return int(match[1]) if match else 99  # 每日构建没有版本号，按最新的算


@functools.cache
def has_filter(name):
    return bool(re.search(rf"\b{name}\b", run("ffmpeg", "-hide_banner", "-filters").stdout))


def graph_option():
    """滤镜图写成文件时的参数名，FFmpeg 7 改过一次。"""
    return "-/filter_complex" if ffmpeg_major() >= 7 else "-filter_complex_script"


class FrameSink:
    """把几段画面依次接成一条 MP4。每段由一个 ffmpeg 解成原始帧，直接送进同一个编码器：
    不二次压缩，剪点再多也只同时开一段原片，4K 素材不会把内存吃满。"""

    def __init__(self, output, width, height, fps, preset, crf):
        self.log = tempfile.TemporaryFile()
        color = ["-vf", "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709"]
        self.process = subprocess.Popen(
            [tool("ffmpeg"), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{width}x{height}", "-framerate", str(fps),
             "-i", "-", "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-profile:v", "high", "-pix_fmt", "yuv420p", *color,
             "-movflags", "+faststart", str(output)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.log, bufsize=0)

    def add(self, frames, inputs, graph_file, extra=(), cwd=None):
        """跑一段：滤镜图里要有 [v]。extra 是同一条命令的其他输出，比如声音。"""
        command = [tool("ffmpeg"), "-y", "-v", "error", *map(str, inputs), graph_option(), str(graph_file), "-map", "[v]", "-frames:v", str(frames),
                   "-f", "rawvideo", "-pix_fmt", "yuv420p", "pipe:1", *map(str, extra)]
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=self.process.stdin, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                              errors="replace", cwd=cwd)
        if self.process.poll() is not None:
            raise ToolError(f"编码失败：\n{self.errors()}")
        if done.returncode:
            raise ToolError(f"ffmpeg 执行失败：\n{last_lines(done.stderr)}")

    def errors(self):
        self.log.seek(0)
        return last_lines(self.log.read().decode("utf-8", "replace"))

    def __enter__(self):
        return self

    def __exit__(self, kind, value, trace):
        self.process.stdin.close()
        if kind is not None:
            self.process.kill()
        code = self.process.wait()
        errors = self.errors()
        self.log.close()
        if kind is None and code:
            raise ToolError(f"编码失败：\n{errors}")


HDR = {"arib-std-b67": "HLG", "smpte2084": "HDR10 / 杜比视界"}


def sdr_filter(stream):
    """iPhone 默认拍 HDR。不转成普通色彩的话，图卡和字幕的颜色会跑。SDR 素材返回空。"""
    if stream.get("color_transfer") not in HDR:
        return ""
    if not has_filter("zscale"):
        raise ToolError(f"有一段原片是 {HDR[stream['color_transfer']]}，要转成普通色彩才能剪，但这个 FFmpeg 没有 zscale 滤镜，换完整版再跑；"
                        "或者在手机里关掉 HDR 重新导出")
    return ("zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=mobius:param=0.3:desat=0,"
            "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,")


def to_bt709(stream):
    """接在 scale 后面的参数：统一成 bt709、电视范围。没标颜色的，按大小猜。"""
    if stream.get("color_transfer") in HDR:
        source = "bt709"
    elif stream.get("color_space") in (None, "unknown"):
        source = "bt709" if min(stream["width"], stream["height"]) >= 700 else "bt601"
    else:
        source = "auto"
    return f":in_color_matrix={source}:out_color_matrix=bt709:out_range=tv"


def count_frames(file):
    out = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
              "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", file).stdout
    return int(out.strip().strip(","))


def ffprobe(file):
    return json.loads(run("ffprobe", "-v", "error", "-show_format", "-show_streams",
                          "-of", "json", file).stdout)


def video_stream(info, file="视频"):
    stream = next((s for s in info["streams"] if s["codec_type"] == "video"
                   and not s.get("disposition", {}).get("attached_pic")), None)
    if stream is None:
        raise ToolError(f"{file} 里没有画面")
    return stream


def audio_stream(info):
    return next((s for s in info["streams"] if s["codec_type"] == "audio"), None)


def cache_dir(*parts):
    """运行状态放用户缓存目录，不写进 skill 目录。可以用 ALLIN_CACHE_DIR 改位置。"""
    if os.environ.get("ALLIN_CACHE_DIR"):
        base = Path(os.environ["ALLIN_CACHE_DIR"]).expanduser()
    elif os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"]) / "all-in-embodied"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "all-in-embodied"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "all-in-embodied"
    path = base.joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def new_file(path, force=False, sources=()):
    """输出文件已存在时默认停下，免得盖掉验收过的版本。sources 是这次要读的原片，加了 --force 也不让盖。"""
    path = Path(path).resolve()
    if any(path == Path(source).resolve() for source in sources):
        raise ToolError(f"输出不能和要读的文件是同一个：{path}")
    if path.exists() and not force:
        raise ToolError(f"{path} 已经存在。换个文件名，或者加 --force 覆盖。")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


MAX_SECONDS = 170  # 竖版口播最长 2 分 50 秒；横版补充讲解不限


def too_long(seconds, limit, portrait):
    """超时就返回一句话，没超返回 None。limit 是 None 用默认，0 不查。"""
    if limit is None:
        limit = MAX_SECONDS if portrait else 0
    if not limit or seconds <= limit + 0.5:
        return None
    clock = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}"
    return f"全长 {clock(round(seconds))}，超过 {clock(limit)}，再剪掉 {math.ceil(seconds - limit)} 秒；先剪什么见 口播粗剪.md 第 3 节"


def main_guard(main):
    """统一入口：中文报错，退出码 1。"""
    use_utf8_output()
    try:
        sys.exit(main() or 0)
    except ToolError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"{type(exc).__name__}：{exc}")
    except KeyboardInterrupt:
        sys.exit(130)
