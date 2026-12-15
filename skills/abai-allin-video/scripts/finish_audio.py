"""人声收尾：降噪、统一响度、限幅。画面原样保留，不重新编码。

  python finish_audio.py measure 合成.mp4
  python finish_audio.py measure 合成.mp4 --at 12.1-12.6      量这一段停顿的底噪，室内 -60 dB 左右就够
  python finish_audio.py apply 合成.mp4 --output 成片.mp4
  python finish_audio.py reuse 新合成.mp4 --audio-from 上一版成片.mp4 --output 成片_v2.mp4      只改了画面，声音照搬

旁边有同名 .srt 的，会一起带到成片旁边。
先量响度，再用一个固定增益推到目标值，最后限幅；不用会忽大忽小的动态归一。
降噪滤镜会让声音晚一点点，脚本按实测值补回来，保持音画同步。
降噪的轻重默认自己定：量这条片子停顿处的底噪，选了哪档、为什么，写在结果的 denoise 和 denoise_why 里。
"""
from __future__ import annotations

from _audio import contrast, envelope, floor, level_between, loudness
from _common import ToolError, audio_stream, ffprobe, main_guard, new_file, run, video_stream

import argparse
import json
import math
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

RATE = 48000
# 每档：滤镜链，以及它让声音晚了多少个采样（48 kHz，在 FFmpeg 7.1 和 9.1 上实测：afftdn 1200，anlmdn 384）。
DENOISE = {
    "none": ("", 0),
    "light": ("highpass=f=80,afftdn=nr=12:nf=-40", 1200),
    "strong": ("highpass=f=90,lowpass=f=11000,afftdn=nr=28:nf=-40:tn=1,anlmdn=s=0.0003:p=0.002:r=0.006,"
               "agate=threshold=0.02:ratio=6:attack=3:release=180:range=0.03", 1584),
}
LIMIT = 0.89  # 约 −1 dBFS
NOISY = -43  # 停顿处比这还响就用 strong。作者三期实录剪紧以后：-45.7 用轻的就够，-42.3 用轻的被说杂音多，街上 -39 到 -36
QUIET_INPUT = -26  # 比这还小声的录音先提到 −24 再降噪：静音门的门槛是固定的，录得小会把轻的人声一起压掉


def report(file):
    level, peak = loudness(file)
    return {"file": str(file), "lufs": None if math.isinf(level) else level,
            "true_peak_dbtp": None if math.isinf(peak) else peak, **(floor(file) or {})}


def carry_subtitles(source, output, force):
    """合成.srt → 成片.srt，省得后面的检查和预览找不到字幕。"""
    srt = source.with_suffix(".srt")
    if not srt.is_file():
        return None
    target = new_file(output.with_suffix(".srt"), force, [srt])
    shutil.copyfile(srt, target)
    return str(target)


def reuse(args):
    """返修只动了画面：把验收过的声音原样接到新画面上，一个采样都不改。"""
    video, old = args.file.resolve(strict=True), args.audio_from.resolve(strict=True)
    output = new_file(args.output, args.force, [video, old])
    new_stream, old_stream = video_stream(ffprobe(video)), video_stream(ffprobe(old))
    if (new_stream["nb_frames"], new_stream["avg_frame_rate"]) != (old_stream["nb_frames"], old_stream["avg_frame_rate"]):
        raise ToolError(f"两版画面长度不一样（{new_stream['nb_frames']} 帧和 {old_stream['nb_frames']} 帧），剪点改过了，声音要用 apply 重做")
    run("ffmpeg", "-y", "-v", "error", "-xerror", "-i", video, "-i", old, "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
        "-movflags", "+faststart", output)
    print(json.dumps({"video": str(output), "audio_from": str(old), "srt": carry_subtitles(video, output, args.force)}, ensure_ascii=False))


def span(text):
    start, _, end = text.partition("-")
    if not end or not 0 <= float(start) < float(end):
        raise argparse.ArgumentTypeError("写成 起-止，例如 12.1-12.6")
    return float(start), float(end)


def measure(args):
    rows = []
    for file in args.files:
        row = report(file.resolve(strict=True))
        if args.at:
            row["at_db"] = {f"{a:g}-{b:g}": level_between(file, a, b) for a, b in args.at}
        rows.append(row)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


def choose(source):
    """按停顿处的底噪选档。返回 (档, 为什么)。"""
    found = contrast(envelope(source))
    if found is None:
        return "light", "太短，量不出底噪，用轻的"
    noise, speech, _ = found
    if speech - noise < 8:
        return "light", "几乎没有停顿，分不清底噪和人声，用轻的；听着吵再改 strong"
    if noise >= NOISY:
        return "strong", f"停顿处底噪 {noise} dB，比 {NOISY} 响，用强的；核对句尾有没有被吃掉"
    return "light", f"停顿处底噪 {noise} dB，比 {NOISY} 安静，轻的就够"


def apply(args):
    source = args.file.resolve(strict=True)
    info = ffprobe(source)
    audio = audio_stream(info)
    if audio is None:
        raise ToolError("这个视频没有音轨")
    output = new_file(args.output, args.force, [source])
    picked, why = choose(source) if args.denoise == "auto" else (args.denoise, "你指定的")
    chain, delay = DENOISE[picked]
    samples = round(float(audio.get("duration") or info["format"]["duration"]) * RATE)
    original, _ = loudness(source)
    lift = -24 - original if chain and math.isfinite(original) and original < QUIET_INPUT else 0
    clean = f"aresample={RATE}" + (f",volume={lift:.2f}dB" if lift else "") + ("," + chain if chain else "")
    if delay:
        clean += f",atrim=start_sample={delay},asetpts=N/SR/TB,apad=whole_len={samples}"
    with TemporaryDirectory(dir=output.parent, prefix=".finish-audio-") as folder:
        wav, movie = Path(folder) / "clean.wav", Path(folder) / "out.mp4"
        run("ffmpeg", "-v", "error", "-i", source, "-map", "0:a:0", "-af", clean,
            "-c:a", "pcm_f32le", "-ar", RATE, "-ac", 2, wav)  # 统一出双声道：FFmpeg 9.1 把单声道编成 192k AAC，碰到绝对静音会卡死
        level, _ = loudness(wav)
        if math.isinf(level):
            raise ToolError("整段几乎没有声音，不做响度处理")
        gain = args.target - level
        for _ in range(3):  # 限幅会压掉一点响度，量一次补一次
            final = f"volume={gain:.3f}dB,alimiter=limit={LIMIT}:level=false:latency=true"
            reached, _ = loudness(wav, final)
            if abs(reached - args.target) <= 0.2:
                break
            gain += args.target - reached
        run("ffmpeg", "-v", "error", "-xerror", "-i", source, "-i", wav, "-map", "0:v?", "-map", "1:a:0",
            "-c:v", "copy", "-af", final, "-c:a", "aac", "-b:a", "192k", "-ar", RATE,
            "-movflags", "+faststart", movie)
        movie.replace(output)
    subtitles = carry_subtitles(source, output, args.force)
    after = report(output)
    after["srt"] = subtitles
    after["lift_before_denoise_db"] = round(lift, 1)
    after["gain_db"], after["denoise"], after["denoise_why"], after["delay_fixed_ms"] = round(gain, 2), picked, why, round(delay / RATE * 1000, 1)
    print(json.dumps({"before": report(source), "after": after}, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    look = commands.add_parser("measure", help="只量，不改")
    look.add_argument("files", type=Path, nargs="+")
    look.add_argument("--at", type=span, action="append", help="只量这一段，可以写多次")
    look.set_defaults(handler=measure)
    work = commands.add_parser("apply", help="降噪、统一响度，另存一份")
    work.add_argument("file", type=Path)
    work.add_argument("--output", type=Path, required=True)
    work.add_argument("--denoise", choices=("auto", *DENOISE), default="auto",
                      help="默认 auto，按停顿处的底噪自己选。none 不降噪；light 房间底噪；strong 风扇、机房、街上")
    work.add_argument("--target", type=float, default=-15.0, help="目标响度，默认 -15 LUFS")
    work.add_argument("--force", action="store_true")
    work.set_defaults(handler=apply)
    same = commands.add_parser("reuse", help="画面换了、时长没变：声音照搬上一版")
    same.add_argument("file", type=Path, help="新的合成画面")
    same.add_argument("--audio-from", type=Path, required=True, help="声音已经验收过的上一版成片")
    same.add_argument("--output", type=Path, required=True)
    same.add_argument("--force", action="store_true")
    same.set_defaults(handler=reuse)
    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main_guard(main)
