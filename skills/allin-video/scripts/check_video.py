"""成片技术检查：能不能完整解码、超没超时、音画长度、帧率、颜色、响度、一大一小、黑屏、停顿、字幕，再出一张抽帧总览。

  python check_video.py 成片.mp4 --out 验收/
  python check_video.py 成片.mp4 --out 验收/ --every 3 --srt 字幕.srt

它只查机器能查的。字幕对不对、剪点顺不顺、图有没有讲错，要人看过听过才算。
"""
from __future__ import annotations

from _audio import blocks, contrast, envelope, floor, loudness, quiet_ranges
from _common import HDR, ToolError, audio_stream, ffprobe, main_guard, run, too_long, video_stream
from _subtitles import read_srt, short_issues

import argparse
import json
import math
import re
import statistics
from pathlib import Path


PAUSE = 0.6         # 停顿超过这么久就列出来
UNEVEN = 5          # 连着一段比全片典型响度高或低这么多 dB 就提醒


def black_ranges(video):
    log = run("ffmpeg", "-hide_banner", "-nostats", "-i", video, "-an", "-vf", "blackdetect=d=0.3:pix_th=0.08", "-f", "null", "-").stderr
    return [[float(a), float(b)] for a, b in re.findall(r"black_start:(\d+(?:\.\d+)?)\s+black_end:(\d+(?:\.\d+)?)", log)]


def uneven(video):
    """哪一段说话明显比别处大或小。一条成片整体到了 −15，主讲和补录照样可能差 10 dB。"""
    rows = blocks(video)
    if len(rows) < 4:
        return []
    typical = statistics.median(level for _, level in rows)
    found = []
    for at, level in rows:
        if abs(level - typical) < UNEVEN or level < typical - 20:
            continue
        if found and at - found[-1]["to"] < 0.2 and (found[-1]["db"] > 0) == (level > typical):
            found[-1]["to"] = at + 3
        else:
            found.append({"from": at, "to": at + 3, "db": round(level - typical, 1)})
    return [row for row in found if row["to"] - row["from"] >= 5.9]  # 一句话轻重不算，连着两格才算


def bare_speech(levels, threshold, cues, duration):
    """有人声的音量、却没有字幕的地方。"""
    covered = quiet_ranges(levels, threshold, 0.1, duration) + [(a - 0.15, b + 0.15) for a, b, _ in cues]
    found, at = [], 0.0
    for a, b in sorted([*covered, (duration, duration)]):
        if a - at >= 0.6:
            found.append([round(at, 2), round(a, 2)])
        at = max(at, b)
    return found


def contact_sheet(video, out, duration, every, portrait):
    count = max(1, math.ceil(duration / every))
    columns = 10 if portrait else 5
    rows_per_page, pages = 4, []
    width = 216 if portrait else 432
    per_page = columns * rows_per_page
    for page in range(math.ceil(count / per_page)):
        start = page * per_page * every
        file = out / f"抽帧总览_{page + 1}.jpg"
        left = min(per_page, count - page * per_page)
        run("ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", video, "-vf",
            f"fps=1/{every}:round=up:start_time=0,scale={width}:-2,tile={columns}x{math.ceil(left / columns)}:padding=6:margin=6:color=white",
            "-frames:v", "1", "-q:v", "3", file)
        pages.append(str(file))
    return pages


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="报告和总览图放哪")
    parser.add_argument("--srt", type=Path, help="顺便查字幕的每行字数、重叠和越界")
    parser.add_argument("--max-chars", type=int, default=17, help="字幕每行最多几个字，竖版默认 17，横版可写 19")
    parser.add_argument("--every", type=float, default=3, help="每几秒抽一帧，默认 3")
    parser.add_argument("--target", type=float, default=-15.0, help="目标响度，默认 -15 LUFS")
    parser.add_argument("--max-seconds", type=float, help="最长多少秒，竖版默认 170（2 分 50 秒），横版不查；用户说这期可以长，就写他说的数，0 是不查")
    args = parser.parse_args()
    if not 0.5 <= args.every <= 60:
        raise ToolError("--every 要在 0.5–60 秒之间")
    video = args.video.resolve(strict=True)
    args.out.mkdir(parents=True, exist_ok=True)
    info = ffprobe(video)
    vs, aus = video_stream(info, video), audio_stream(info)
    duration = float(vs.get("duration") or info["format"]["duration"])
    rate = vs.get("avg_frame_rate", "0/1").split("/")
    fps = round(float(rate[0]) / float(rate[1]), 3) if len(rate) == 2 and float(rate[1]) else None
    problems = []
    result = {"file": str(video), "size_mb": round(video.stat().st_size / 1e6, 1), "width": vs["width"],
              "height": vs["height"], "fps": fps, "video_codec": vs["codec_name"], "pix_fmt": vs.get("pix_fmt"),
              "duration_seconds": round(duration, 3)}
    decoded = run("ffmpeg", "-v", "error", "-i", video, "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-").stderr.strip()
    if decoded:
        problems.append("解码时有报错：" + decoded.splitlines()[0])
    over = too_long(duration, args.max_seconds, vs["height"] > vs["width"])
    if over:
        problems.append(over)
    black = black_ranges(video)
    result["black_ranges"] = black
    if black:
        problems.append(f"有 {len(black)} 处黑屏")
    if vs.get("pix_fmt") != "yuv420p":
        problems.append(f"像素格式是 {vs.get('pix_fmt')}，部分手机和平台只认 yuv420p")
    if vs.get("color_transfer") in HDR or "bt2020" in str(vs.get("color_space")):
        problems.append(f"成片还带着 {HDR.get(vs.get('color_transfer'), 'BT.2020')} 标记，平台上颜色会不对")
    cues, levels, measured = read_srt(args.srt) if args.srt else [], [], None
    if aus is None:
        problems.append("没有音轨")
    else:
        audio_duration = float(aus.get("duration") or info["format"]["duration"])
        result["audio_codec"], result["audio_duration_seconds"] = aus["codec_name"], round(audio_duration, 3)
        if abs(audio_duration - duration) > 0.15:
            problems.append(f"画面 {duration:.2f} 秒，声音 {audio_duration:.2f} 秒，差得太多")
        level, peak = loudness(video)
        result["lufs"] = None if math.isinf(level) else level
        result["true_peak_dbtp"] = None if math.isinf(peak) else peak
        if math.isinf(level):
            problems.append("整片没有声音")
        elif abs(level - args.target) > 1:
            problems.append(f"响度 {level} LUFS，目标是 {args.target}")
        if peak > -0.1:
            problems.append(f"真峰值 {peak} dBTP，可能破音")
        result.update(floor(video) or {})
        result["uneven_loudness"] = uneven(video)
        for row in result["uneven_loudness"]:
            problems.append(f"{row['from']:.0f}–{row['to']:.0f} 秒比别处{'大' if row['db'] > 0 else '小'} {abs(row['db'])} dB，多半是补录没拉平")
        levels = envelope(video)
        measured = contrast(levels)
        pauses = quiet_ranges(levels, measured[2], PAUSE, duration) if measured else []
        result["pauses"] = [[a, b] for a, b in pauses if a > 0.1 and b < duration - 0.1]  # 片头片尾的空档不算
        if result["pauses"]:
            longest = max(b - a for a, b in result["pauses"])
            problems.append(f"有 {len(result['pauses'])} 处 {PAUSE} 秒以上的停顿，最长 {longest:.1f} 秒，看看要不要剪")
    if args.srt:
        result["subtitle_issues"] = short_issues(cues, args.max_chars, duration)
        if result["subtitle_issues"]:
            problems.append(f"字幕有 {len(result['subtitle_issues'])} 处要看")
        result["speech_without_subtitle"] = bare_speech(levels, measured[2], cues, duration) if measured else []
        if result["speech_without_subtitle"]:
            problems.append(f"有 {len(result['speech_without_subtitle'])} 处有声音但没有字幕：漏转了，或者是演示原声，对一下")
    result["contact_sheets"] = contact_sheet(video, args.out, duration, args.every, vs["height"] > vs["width"])
    result["problems"] = problems
    result["still_needs_a_person"] = ["剪点顺不顺（先用 transcribe.py compare 重新转写核对）", "图和数字对照资料", "在手机预览里看遮挡"]
    report = args.out / "技术检查.json"
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    main_guard(main)
