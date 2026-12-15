"""口播粗剪：找停顿、出一份保留清单初稿、按清单拼成一条 MP4，字幕跟着重排。

  python rough_cut.py inspect 主讲.mp4 补录.mp4                              停顿在哪
  python rough_cut.py draft 主讲.mp4 --srt 转写/主讲.srt --out keep.json       按停顿切成一句一段，标出重复和口头禅
  python rough_cut.py render --plan keep.json --output 粗剪.mp4 --timeline 时间线.json
  python rough_cut.py render --plan keep.json --output 小样.mp4 --proxy
  python rough_cut.py when 粗剪.逐字.json 抓空 --from 12.4                     成片里第几秒说到这个词
"""
from __future__ import annotations

from _audio import contrast, envelope, loudness, quiet_ranges
from _common import (FrameSink, ToolError, audio_stream, count_frames, ffprobe, main_guard, new_file, run, sdr_filter, to_bt709, too_long,
                     video_stream)
from _subtitles import map_cues, map_words, read_srt, read_words, tighten, to_srt
from _text import plain

import argparse
import array
import difflib
import functools
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

SAMPLE_RATE = 48000
SPEED_MIN, SPEED_MAX = 0.5, 2.0
FILLERS = {"呃", "嗯", "啊", "额", "就是", "就是说", "然后", "然后呢", "所以", "那个", "这个", "就", "对", "对吧", "怎么说呢", "就是啥呢", "就是那个"}
BEFORE, AFTER = 0.08, 0.16   # 剪点离人声多远：字头前留一点，字尾留长一点


def positive_seconds(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise ToolError("时长必须是大于 0 的数")
    return seconds


@dataclass(frozen=True)
class Source:
    name: str
    file: Path
    audio: int | None
    duration: float
    ratio: float
    srt: Path | None
    words: Path | None
    gain: float | None
    stream: dict = field(hash=False, compare=False)


@dataclass(frozen=True)
class Clip:
    source: Source
    start: float
    end: float
    speed: float
    frames: int


def display_ratio(stream):
    """播放时看到的宽高比，算上像素比例和手机竖拍的旋转标记。"""
    width, height = stream["width"], stream["height"]
    sar = stream.get("sample_aspect_ratio", "1:1").split(":")
    if len(sar) == 2 and all(part.isdigit() and int(part) for part in sar):
        width = width * int(sar[0]) / int(sar[1])
    turn = next((abs(int(d["rotation"])) for d in stream.get("side_data_list", []) if "rotation" in d), 0)
    return height / width if turn % 180 == 90 else width / height


def open_source(name, file, srt=None, words=None, gain=None):
    info = ffprobe(file)
    video, audio = video_stream(info, file), audio_stream(info)
    origin = float(info["format"].get("start_time", 0))  # 画面和声音共用容器的时间零点
    if video.get("duration") not in (None, "N/A"):
        duration = float(video.get("start_time", origin)) - origin + float(video["duration"])
    else:
        duration = info["format"]["duration"]
    if srt and words is None:
        beside = srt.with_name(srt.stem + ".转写.json")  # transcribe.py 就放在字幕旁边
        words = beside if beside.is_file() else None
    return Source(name, file, audio["index"] if audio else None, positive_seconds(duration), display_ratio(video), srt, words, gain, video)


# ------------------------------------------------------------------ 找停顿、出初稿
def listen(source, minimum):
    """一条素材的停顿。返回 (说明, 区间)。"""
    if source.audio is None:
        return {"has_audio": False}, []
    levels = envelope(source.file, f"0:{source.audio}")
    found = contrast(levels)
    if found is None:
        return {"has_audio": True, "note": "太短，没法找停顿"}, []
    floor_db, speech, threshold = found
    info = {"has_audio": True, "floor_db": floor_db, "speech_db": speech, "threshold_db": threshold}
    if speech - floor_db < 8:
        info["note"] = "说话和底噪差不到 8 dB，下面的停顿不可靠，以重新转写为准"
    return info, quiet_ranges(levels, threshold, minimum, source.duration)


def heard_words(source):
    """逐字时间，按音量收紧过。"""
    if source.words is None:
        return []
    words = read_words(source.words)
    return tighten(words, listen(source, 0.1)[1]) if source.audio is not None else words


def inspect(args):
    minimum = positive_seconds(args.min_quiet)
    results = []
    for file in args.files:
        source = open_source(file.stem, file.resolve(strict=True))
        info, ranges = listen(source, minimum)
        results.append({"file": str(source.file), "duration": source.duration, **info,
                        "pauses": [{"start": a, "end": b, "seconds": round(b - a, 2)} for a, b in ranges]})
    print(json.dumps(results, ensure_ascii=False, indent=2))


def sentences(words, pause):
    groups = [[words[0]]]
    for previous, word in zip(words, words[1:]):
        if word[0] - previous[1] >= pause:
            groups.append([])
        groups[-1].append(word)
    return groups


def remarks(text, following):
    notes, clean = [], plain(text)
    if clean in FILLERS:
        notes.append("只有口头禅")
    ahead = plain(following)
    if len(clean) >= 2 and ahead:
        same = difflib.SequenceMatcher(None, clean, ahead[:len(clean) + 2], autojunk=False).ratio()
        if same >= 0.6 or ahead.startswith(clean[:4]):
            notes.append("像是没说好，后面又说了一遍")
    return notes


def beside(file, base):
    """清单里的路径写成相对清单的，挪文件夹也能用；不在一棵目录下就写全。"""
    return file.relative_to(base).as_posix() if file.is_relative_to(base) else str(file)


def draft(args):
    source = open_source("talk", args.file.resolve(strict=True), args.srt.resolve(strict=True))
    if source.words is None:
        raise ToolError(f"{args.srt} 旁边没有 {args.srt.stem}.转写.json，先用 transcribe.py run 转写")
    words = [word for word in heard_words(source) if plain(word[2])]
    if not words:
        raise ToolError("转写里一个字都没有")
    info, _ = listen(source, 0.2)
    output = new_file(args.out, args.force, [source.file, source.srt, source.words])
    groups = sentences(words, args.pause)
    texts = ["".join(word[2] for word in group).strip() for group in groups]
    rows, last_end = [], 0.0
    for i, (group, text) in enumerate(zip(groups, texts)):
        following = groups[i + 1][0][0] if i + 1 < len(groups) else source.duration
        start = round(max(last_end, group[0][0] - BEFORE), 2)
        end = round(min(source.duration, (group[-1][1] + following) / 2, group[-1][1] + AFTER), 2)
        if end - start < 0.1:
            continue
        row = {"source": "talk", "start": start, "end": end, "text": text}
        notes = remarks(text, texts[i + 1] if i + 1 < len(texts) else "")
        if start - last_end >= 2:
            notes.append(f"前面 {start - last_end:.1f} 秒没转出字，确认是不是真的没说话")
        if notes:
            row["check"] = "；".join(notes)
        rows.append(row)
        last_end = end
    plan = {"sources": {"talk": {"video": beside(source.file, output.parent), "srt": beside(source.srt, output.parent)}}, "keep": rows}
    output.write_text(json.dumps(plan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"plan": str(output), "segments": len(rows), "kept_seconds": round(sum(r["end"] - r["start"] for r in rows), 1),
                      "source_seconds": round(source.duration, 1), "to_check": sum("check" in r for r in rows), **info},
                     ensure_ascii=False))


# ------------------------------------------------------------------ 读清单
def read_plan(path, fps):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    clips, sources, used = [], {}, {}
    for number, entry in enumerate(data["keep"], 1):
        key = entry["source"]
        if key not in sources:
            config = data["sources"][key]
            find = lambda name: (path.parent / config[name]).resolve(strict=True) if config.get(name) else None
            gain = None if config.get("gain_db") is None else float(config["gain_db"])
            sources[key] = open_source(key, find("video"), find("srt"), find("words"), gain)
        source = sources[key]
        start, end, speed = float(entry["start"]), float(entry["end"]), float(entry.get("speed", 1))
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
            raise ToolError(f"第 {number} 段（{key}）的起止时间不对：{start}–{end}")
        if end > source.duration + 0.02:
            raise ToolError(f"第 {number} 段（{key}）的结束时间 {end} 超过原片时长 {source.duration:.3f}")
        if not SPEED_MIN <= speed <= SPEED_MAX:
            raise ToolError(f"第 {number} 段（{key}）的 speed 要在 {SPEED_MIN}–{SPEED_MAX} 之间")
        if not entry.get("repeat"):
            for other, a, b in used.get(key, []):
                if min(end, b) - max(start, a) > 0.03:
                    raise ToolError(f"第 {number} 段（{start}–{end}）和第 {other} 段（{a}–{b}）重叠，重叠的部分会播两遍。"
                                    "真要重复用，就在这一段写 \"repeat\": true")
            used.setdefault(key, []).append((number, start, end))
        end = min(end, source.duration)
        frames = round((end - start) / speed * fps)
        if frames < 1:
            raise ToolError(f"第 {number} 段（{key}）不到一帧")
        clips.append(Clip(source, start, end, speed, frames))
    if not clips:
        raise ToolError("清单里至少要有一段 keep")
    hold = float(data.get("hold_end", 0))
    if not 0 <= hold <= 5:
        raise ToolError("hold_end（片尾定格几秒）要在 0–5 之间")
    return clips, round(hold * fps)


def timeline(clips, fps):
    """每一段在成片里的位置，给图卡、章节、版面用。秒数留 6 位，四舍五入到 3 位会让换版面晚一帧。"""
    rows, offset = [], 0
    for clip in clips:
        rows.append({"source": clip.source.name, "file": clip.source.file.name, "source_start": clip.start, "source_end": clip.end,
                     "speed": clip.speed, "start": round(offset / fps, 6), "end": round((offset + clip.frames) / fps, 6)})
        offset += clip.frames
    return rows


# ------------------------------------------------------------------ 渲染
def fit(source, width, height):
    """比例差不到 3% 就铺满裁边，免得留一条细黑边；差得多就完整放进去，两边留黑。"""
    color = to_bt709(source.stream)
    if abs(source.ratio / (width / height) - 1) < 0.03:
        return f"scale={width}:{height}:force_original_aspect_ratio=increase:force_divisible_by=2{color},crop={width}:{height}"
    return (f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2{color},"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2")


def rate(text):
    top, _, bottom = (text or "0").partition("/")
    return float(top) / float(bottom or 1) if float(bottom or 1) else 0.0


def preroll(clip):
    """从剪点前面一点开始读。可变帧率的素材（录屏最常见）画面会停很久，不往前读，
    剪点后的第一帧就会被当成剪点那一刻，画面比声音早一截。"""
    nominal, average = rate(clip.source.stream.get("r_frame_rate")), rate(clip.source.stream.get("avg_frame_rate"))
    steady = nominal and average and abs(nominal / average - 1) < 0.02
    return min(clip.start, 0.2 if steady else 3.0)


def clip_graph(clip, width, height, fps, fade_ms, hold):
    """一段的输入参数和滤镜图。画面和声音都从剪点那一刻对齐，再补到整帧。"""
    seconds, samples, lead = clip.frames / fps, clip.frames * SAMPLE_RATE // fps, preroll(clip)
    inputs = ["-ss", f"{clip.start - lead:.6f}", "-t", f"{clip.end - clip.start + lead + 0.1:.6f}", "-i", clip.source.file]
    video = (f"[0:{clip.source.stream['index']}]setpts=(PTS-{lead:.6f}/TB)/{clip.speed},fps={fps}:start_time=0,"
             f"scale=trunc(iw*sar/2)*2:ih,setsar=1,{sdr_filter(clip.source.stream)}{fit(clip.source, width, height)},setsar=1,"
             f"tpad=stop_mode=clone:stop_duration={seconds:.6f},trim=end_frame={clip.frames},setpts=N/({fps}*TB),"
             + (f"tpad=stop_mode=clone:stop={hold}," if hold else "") + "format=yuv420p[v]")
    stereo = "aformat=sample_fmts=flt:channel_layouts=stereo"
    if clip.source.audio is None:
        return inputs, f"{video};\nanullsrc=r={SAMPLE_RATE}:cl=stereo,{stereo},atrim=end_sample={samples}[a]"
    fade = min(fade_ms / 1000, seconds / 4)
    audio = (f"[0:{clip.source.audio}]aresample={SAMPLE_RATE}:async=1:first_pts=0,atrim=start={lead:.6f},asetpts=PTS-STARTPTS"
             + (f",atempo={clip.speed}" if clip.speed != 1 else "")
             + f",{stereo},apad=whole_len={samples},atrim=end_sample={samples},asetpts=N/SR/TB"
             + (f",afade=t=in:d={fade:.4f},afade=t=out:st={seconds - fade:.6f}:d={fade:.4f}" if fade > 0 else ""))
    return inputs, f"{video};\n{audio}[a]"


def level_gains(clips, sounds, work):
    """主讲和补录常常一大一小。给有字幕的素材量响度，补到和说得最多的那条一样。清单里写了 gain_db 的照写的来。"""
    spoken = {}
    for clip, sound in zip(clips, sounds):
        if clip.source.audio is not None:
            spoken.setdefault(clip.source, []).append((clip.frames, sound))
    gains, notes = {source: source.gain or 0.0 for source in spoken}, []
    talks = [source for source in spoken if source.srt and source.gain is None]
    if len(talks) < 2:
        return gains, notes
    measured, joined = {}, work / "level.f32"
    for source in talks:
        joined.write_bytes(b"".join(sound.read_bytes() for _, sound in spoken[source]))
        measured[source] = loudness(joined, raw=True)[0]
    main = max(talks, key=lambda source: sum(frames for frames, _ in spoken[source]))
    for source in talks:
        difference = measured[main] - measured[source]
        if math.isfinite(difference) and abs(difference) >= 1:
            gains[source] = round(max(-15.0, min(15.0, difference)), 1)
        notes.append({"source": source.name, "lufs": measured[source] if math.isfinite(measured[source]) else None, "gain_db": gains[source]})
    return gains, notes


def join_sound(clips, sounds, gains, target, tail_samples):
    with target.open("wb") as out:
        for clip, sound in zip(clips, sounds):
            factor = 10 ** (gains.get(clip.source, 0.0) / 20)
            data = sound.read_bytes()
            if factor != 1:
                samples = array.array("f")
                samples.frombytes(data)
                data = array.array("f", (value * factor for value in samples)).tobytes()
            out.write(data)
        out.write(bytes(8 * tail_samples))  # 片尾定格那一段没有声音


def render(args):
    width, height, preset, crf = args.width, args.height, args.preset, 18
    if args.proxy:
        width, height, preset, crf = round(width / 4) * 2, round(height / 4) * 2, "veryfast", 28
    if min(width, height) < 2 or width % 2 or height % 2:
        raise ToolError("画面宽高必须是正的偶数")
    if not 0 <= args.fade_ms <= 200:
        raise ToolError("--fade-ms 要在 0–200 之间")
    clips, hold = read_plan(args.plan.resolve(strict=True), args.fps)
    if args.output.suffix.lower() != ".mp4":
        raise ToolError("输出文件要以 .mp4 结尾")
    reads = {path for clip in clips for path in (clip.source.file, clip.source.srt, clip.source.words) if path}
    output = new_file(args.output, args.force, reads)
    cues_of = functools.cache(lambda source: read_srt(source.srt) if source.srt else [])
    words_of = functools.cache(heard_words)
    cues, touched = map_cues(clips, args.fps, cues_of, words_of)
    words = map_words(clips, args.fps, words_of)
    srt_output = new_file(output.with_suffix(".srt"), args.force, reads) if cues else None
    words_output = new_file(output.with_name(output.stem + ".逐字.json"), args.force, reads) if words else None
    timeline_output = new_file(args.timeline, args.force, reads) if args.timeline else None
    expected = sum(clip.frames for clip in clips) + hold
    with TemporaryDirectory(dir=output.parent, prefix=".rough-cut-") as folder:
        work = Path(folder)
        picture, movie, sound, graph = work / "picture.mp4", work / "render.mp4", work / "all.f32", work / "graph.txt"
        sounds = [work / f"{index}.f32" for index in range(len(clips))]
        with FrameSink(picture, width, height, args.fps, preset, crf) as sink:
            for index, clip in enumerate(clips):
                extra = hold if index == len(clips) - 1 else 0
                inputs, filters = clip_graph(clip, width, height, args.fps, args.fade_ms, extra)
                graph.write_text(filters, encoding="utf-8")
                sink.add(clip.frames + extra, inputs, graph, ["-map", "[a]", "-f", "f32le", "-ar", SAMPLE_RATE, "-ac", 2, sounds[index]])
        actual = count_frames(picture)
        if actual != expected:
            raise ToolError(f"成片帧数不对：应该 {expected} 帧，实际 {actual} 帧。没有输出文件。")
        gains, levels = level_gains(clips, sounds, work)
        join_sound(clips, sounds, gains, sound, hold * SAMPLE_RATE // args.fps)
        run("ffmpeg", "-y", "-v", "error", "-xerror", "-i", picture, "-f", "f32le", "-ar", SAMPLE_RATE, "-ac", 2, "-i", sound,
            "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", movie)
        run("ffmpeg", "-v", "error", "-xerror", "-i", movie, "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-")
        if cues:
            srt_output.write_text(to_srt(cues), encoding="utf-8", newline="\n")
        if words:
            words_output.write_text(json.dumps(words, ensure_ascii=False, indent=0) + "\n", encoding="utf-8", newline="\n")
        movie.replace(output)
    if timeline_output:
        timeline_output.write_text(json.dumps(timeline(clips, args.fps), ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"video": str(output), "frames": expected, "duration_seconds": expected / args.fps,
                      "srt": str(srt_output) if srt_output else None, "words": str(words_output) if words_output else None,
                      "timeline": str(timeline_output) if timeline_output else None, "levels": levels, "subtitles_cut": touched,
                      "too_long": too_long(expected / args.fps, args.max_seconds, height > width)},
                     ensure_ascii=False, indent=1))


def when(args):
    """某个词在成片里第几秒说到。写了 --from 就再给出离卡片出现多少秒，直接填进卡片的 data-at。"""
    heard, starts = "", []
    for row in json.loads(args.words.read_text(encoding="utf-8-sig")):
        clean = plain(row["text"])
        heard += clean
        starts += [row["start"] + (row["end"] - row["start"]) * i / len(clean) for i in range(len(clean))]
    missing = False
    for text in args.text:
        wanted, at, found = plain(text), -1, []
        while wanted and (at := heard.find(wanted, at + 1)) >= 0:
            found.append(starts[at])
        if args.start is not None:
            found = [t for t in found if t >= args.start - 0.2]
        missing = missing or not found
        tail = lambda t: "" if args.start is None else f"（出现后 {t - args.start:.2f} 秒）"
        print(f"{text}：" + ("，".join(f"{t:.2f} 秒{tail(t)}" for t in found[:6]) or "没找到，可能转写成了别的字，直接看逐字表"))
    return 1 if missing else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    look = commands.add_parser("inspect", help="列出停顿，门槛跟着每条素材的底噪走")
    look.add_argument("files", type=Path, nargs="+")
    look.add_argument("--min-quiet", type=float, default=0.4, help="至少停多少秒才列出来，默认 0.4")
    look.set_defaults(handler=inspect)
    start = commands.add_parser("draft", help="按停顿出一份保留清单初稿，再由人或 AI 删改")
    start.add_argument("file", type=Path)
    start.add_argument("--srt", type=Path, required=True, help="transcribe.py 出的字幕，旁边要有 .转写.json")
    start.add_argument("--out", type=Path, required=True, help="keep.json 放哪")
    start.add_argument("--pause", type=float, default=0.45, help="停多久就分成两段，默认 0.45 秒")
    start.add_argument("--force", action="store_true")
    start.set_defaults(handler=draft)
    cut = commands.add_parser("render", help="按保留清单渲染")
    cut.add_argument("--plan", type=Path, required=True, help="keep.json")
    cut.add_argument("--output", type=Path, required=True)
    cut.add_argument("--width", type=int, default=1080)
    cut.add_argument("--height", type=int, default=1920)
    cut.add_argument("--fps", type=int, choices=(24, 25, 30, 50, 60), default=30)
    cut.add_argument("--fade-ms", type=float, default=15, help="每个切点两侧的淡入淡出，默认 15 毫秒，写 0 关掉")
    cut.add_argument("--preset", default="medium", help="x264 的速度档，默认 medium，赶时间用 veryfast")
    cut.add_argument("--proxy", action="store_true", help="出一半尺寸的低清小样，先核对剪点")
    cut.add_argument("--timeline", type=Path, help="另存一份每段在成片里的起止时间")
    cut.add_argument("--max-seconds", type=float, help="最长多少秒，竖版默认 170（2 分 50 秒），横版不查；超了在结果的 too_long 里说")
    cut.add_argument("--force", action="store_true", help="覆盖已有的输出文件")
    cut.set_defaults(handler=render)
    find = commands.add_parser("when", help="某个词在成片里第几秒说到，给卡片定时用")
    find.add_argument("words", type=Path, help="粗剪时一起出的 .逐字.json")
    find.add_argument("text", nargs="+")
    find.add_argument("--from", dest="start", type=float, help="卡片在成片里第几秒出现")
    find.set_defaults(handler=when)
    args = parser.parse_args()
    return args.handler(args)


if __name__ == "__main__":
    main_guard(main)
