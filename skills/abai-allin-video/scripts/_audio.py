"""量响度、峰值和停顿处的底噪。"""
from __future__ import annotations

from _common import ToolError, run

import math
import re
import statistics

WINDOW = 2400  # 48 kHz 下 50 毫秒
STEP = 0.02    # 找停顿用的音量包络，每格 20 毫秒


def loudness(file, extra="", raw=False):
    """返回整段响度（LUFS）和真峰值（dBTP）。没有声音时响度是 -inf。raw 是 48 kHz 双声道的 f32 裸数据。"""
    reader = ["-f", "f32le", "-ar", 48000, "-ac", 2] if raw else []
    log = run("ffmpeg", "-hide_banner", "-nostats", *reader, "-i", file, "-map", "0:a:0",
              "-af", (extra + "," if extra else "") + "ebur128=peak=true:framelog=quiet", "-f", "null", "-").stderr
    summary = log[log.rfind("Summary:"):]
    level = re.search(r"I:\s*(-?inf|-?\d+(?:\.\d+)?)\s*LUFS", summary)
    peak = re.search(r"Peak:\s*(-?inf|-?\d+(?:\.\d+)?)\s*dBFS", summary)
    if not level:
        raise ToolError(f"{file} 量不出响度，可能没有音轨")
    value = float(level[1])
    return (-math.inf if value <= -70 else value), (float(peak[1]) if peak else -math.inf)


def level_between(file, start, end):
    """指定一段的平均音量（dB）。量停顿处底噪时，挑一段确实没人说话的。"""
    log = run("ffmpeg", "-hide_banner", "-nostats", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", file,
              "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-").stderr
    match = re.search(r"mean_volume:\s*(-?inf|-?\d+(?:\.\d+)?) dB", log)
    if not match:
        raise ToolError(f"{start}–{end} 秒量不出音量")
    return float(match[1]) if "inf" not in match[1] else -120.0


def floor(file):
    """每 50 毫秒算一次音量，报说话处的典型值，和全片最安静的 12% 的典型值。

    剪得紧的片子几乎没有停顿，后一个数会偏高；要看停顿处底噪，用 level_between 量指定的一段。"""
    out = run("ffmpeg", "-v", "error", "-i", file, "-map", "0:a:0",
              "-af", f"aresample=48000,aformat=channel_layouts=mono,asetnsamples={WINDOW},"
                     "astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
              "-f", "null", "-").stdout
    levels = [max(float(v), -120.0) if v != "-inf" else -120.0
              for v in re.findall(r"RMS_level=(-?inf|-?\d+(?:\.\d+)?)", out)]
    if len(levels) < 10:
        return None
    ordered = sorted(levels)
    quiet = ordered[:max(1, len(ordered) * 12 // 100)]
    speech = ordered[len(ordered) * 6 // 10:]
    return {"speech_db": round(statistics.median(speech), 1), "quietest_12pct_db": round(statistics.median(quiet), 1)}


def envelope(file, stream="0:a:0"):
    """每 20 毫秒一个音量（dB），滤掉低频轰鸣，前后各平一格。时间从片子开头算。"""
    out = run("ffmpeg", "-v", "error", "-i", file, "-map", stream, "-vn", "-af",
              "aresample=16000:async=1:first_pts=0,aformat=sample_fmts=flt:channel_layouts=mono,highpass=f=120,lowpass=f=6000,"
              f"asetnsamples=n={round(16000 * STEP)},astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
              "-f", "null", "-").stdout
    raw = [max(float(v), -120.0) if v not in ("-inf", "nan") else -120.0 for v in re.findall(r"RMS_level=(-?inf|nan|-?\d+(?:\.\d+)?)", out)]
    return [sum(raw[max(0, i - 1):i + 2]) / len(raw[max(0, i - 1):i + 2]) for i in range(len(raw))]


def contrast(levels):
    """(底噪, 说话, 门槛)。门槛跟着这条素材走：安静的房间和街上差 10 dB 以上，固定一个数两头都不对。"""
    if len(levels) < 25:
        return None
    ordered = sorted(levels)
    speech = ordered[len(ordered) * 90 // 100]
    floor_db = max(ordered[len(ordered) * 5 // 100], speech - 35)
    return round(floor_db, 1), round(speech, 1), round(floor_db + 0.3 * (speech - floor_db), 1)


def quiet_ranges(levels, threshold, minimum, duration):
    """低于门槛的区间，中间响一下不到 0.1 秒的算连着。"""
    ranges, start = [], None
    for i, level in enumerate([*levels, 999.0]):
        if level < threshold and start is None:
            start = i
        elif level >= threshold and start is not None:
            if ranges and (start - ranges[-1][1]) * STEP < 0.1:
                ranges[-1][1] = i
            else:
                ranges.append([start, i])
            start = None
    found = [(round(a * STEP, 2), round(min(b * STEP, duration), 2)) for a, b in ranges]
    return [(a, b) for a, b in found if b - a >= minimum - 1e-6]


def blocks(file, seconds=3.0):
    """每 3 秒的响度，跳过没人说话的。看主讲和补录是不是一大一小。返回 [(起, LUFS)]。"""
    log = run("ffmpeg", "-hide_banner", "-nostats", "-i", file, "-map", "0:a:0", "-af",
              "ebur128=metadata=1,ametadata=print:key=lavfi.r128.S:file=-",
              "-f", "null", "-").stdout
    rows, at = [], None
    for line in log.splitlines():
        time = re.search(r"pts_time:(\d+(?:\.\d+)?)", line)
        if time:
            at = float(time[1])
            continue
        value = re.match(r"lavfi\.r128\.S=(-?\d+(?:\.\d+)?)", line)
        if value and at is not None and at >= seconds - 0.11 and (not rows or at - rows[-1][0] >= seconds - 0.06):
            rows.append((round(at, 1), float(value[1])))
    return [(round(a - seconds + 0.1, 1), s) for a, s in rows if s > -50]
