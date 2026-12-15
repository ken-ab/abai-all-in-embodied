"""语音转写：出逐字时间、字幕和文稿；也能把成片重新转写一遍，和字幕逐字比对。

  python transcribe.py run 主讲.mp4 --out 转写/ --prompt "具身智能，机械臂，π0.5"
  python transcribe.py run 主讲.mp4 --out 转写/ --start 12.5 --end 20 --retry
  python transcribe.py fix 转写/主讲.srt --terms 术语表.json                                  术语表补了新词，直接改字幕，不用重转
  python transcribe.py compare 粗剪.mp4 --srt 粗剪.srt --timeline 时间线.json --out 验收/      剪点附近的不同排最前

苹果芯片的 Mac 用 mlx-whisper，其他电脑用 faster-whisper，装了哪个用哪个：
  Mac：python -m pip install mlx-whisper        Windows / Linux：python -m pip install faster-whisper
第一次会下载模型。转写只是初稿，术语、数字、人名要听原声改。
"""
from __future__ import annotations

from _audio import contrast, envelope, quiet_ranges
from _common import ToolError, main_guard, run
from _subtitles import read_srt, tighten, to_srt
from _text import PUNCTUATION, glued, length, plain, plain_positions

import argparse
import difflib
import importlib.util
import json
import math
import platform
import re
import sys
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

MLX_MODELS = {"small": "mlx-community/whisper-small-mlx", "medium": "mlx-community/whisper-medium-mlx",
              "large-v3-turbo": "mlx-community/whisper-large-v3-turbo"}
TRIES = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)  # 转得不像话（一直重复、把握太低）就换下一档重转，这是 whisper 自带的办法
BOILERPLATE = re.compile("字幕[君组]|字幕by|谢谢观看|不吝点赞|点赞.{0,3}订阅", re.IGNORECASE)  # 对着杂音硬转时，whisper 爱编的几句
FULL = str.maketrans({"﹐": "，", "﹑": "、", "﹒": "。", "﹔": "；", "﹕": "：", "﹖": "？", "﹗": "！"})
HALF = {",": "，", "!": "！", "?": "？", ";": "；", ":": "："}


def backend(name):
    has = lambda module: importlib.util.find_spec(module) is not None
    mac = sys.platform == "darwin" and platform.machine() == "arm64"
    if name == "auto":
        name = "mlx" if mac and has("mlx_whisper") else "faster" if has("faster_whisper") else ""
    if name == "mlx" and has("mlx_whisper"):
        return "mlx"
    if name == "faster" and has("faster_whisper"):
        return "faster"
    raise ToolError("没装语音转写库。苹果芯片的 Mac：python -m pip install mlx-whisper；其他电脑：python -m pip install faster-whisper")


class Ear:
    """转写引擎。模型只载入一次，整段和补漏的小段都用它。"""

    def __init__(self, args):
        self.args, self.engine = args, backend(args.backend)
        # 中文不给提示词时，小模型常转成繁体，所以总是先垫一句简体。
        self.prompt = ("以下是普通话口播，用简体中文。" if args.language == "zh" else "") + args.prompt or None
        if self.engine == "faster":
            from faster_whisper import WhisperModel
            self.model = WhisperModel(args.model, device=args.device, compute_type="int8" if args.device == "cpu" else "default")

    def hear(self, samples, offset, temperature=TRIES, follow=True):
        """返回 [{start, end, text, words, sure}]，时间加上 offset。follow 是接着上文往下猜。"""
        if self.engine == "mlx":
            import mlx_whisper
            data = mlx_whisper.transcribe(samples, path_or_hf_repo=MLX_MODELS.get(self.args.model, self.args.model), language=self.args.language,
                                          word_timestamps=True, temperature=temperature, initial_prompt=self.prompt,
                                          condition_on_previous_text=follow)
            rows = [(s["start"], s["end"], s["text"], [[w["start"], w["end"], w["word"]] for w in s.get("words", [])],
                     s["avg_logprob"], s["no_speech_prob"], s["compression_ratio"]) for s in data["segments"]]
        else:
            segments, _ = self.model.transcribe(samples, language=self.args.language, word_timestamps=True, vad_filter=False, beam_size=5,
                                                temperature=temperature, initial_prompt=self.prompt, condition_on_previous_text=follow)
            rows = [(s.start, s.end, s.text, [[w.start, w.end, w.word] for w in s.words or []], s.avg_logprob, s.no_speech_prob,
                     s.compression_ratio) for s in segments]
        shift = lambda value: round(float(value) + offset, 3)
        return [{"start": shift(a), "end": shift(b), "text": text.strip(), "words": [[shift(x), shift(y), word] for x, y, word in words],
                 "sure": logprob > -0.9 and silent < 0.6 and ratio < 2.2} for a, b, text, words, logprob, silent, ratio in rows]


def pauses(wav, duration):
    """这条素材的停顿；说话和底噪分不开时返回 None。"""
    levels = envelope(wav)
    found = contrast(levels)
    return None if found is None or found[1] - found[0] < 8 else quiet_ranges(levels, found[2], 0.2, duration)


def made_up(segment, quiet):
    """没人说话的地方冒出来的字：whisper 会把提示词念一遍，或者编一句字幕组的话。"""
    silent = sum(max(0.0, min(b, segment["end"]) - max(a, segment["start"])) for a, b in quiet)
    return segment["end"] - segment["start"] - silent < (0.1 if segment["sure"] else 0.25)


def drop_loops(segment):
    """whisper 偶尔陷进循环，同一句写好几遍，多出来的字全堆在一个时刻上，每个字不到 0.05 秒。没人能这么说话，去掉。"""
    words, kept, run = segment["words"], [], []
    for word in [*words, None]:
        if word and word[1] - word[0] < 0.05:
            run.append(word)
            continue
        kept += run if len(run) < 5 else []
        run = []
        if word:
            kept.append(word)
    if len(kept) < len(words):
        segment["words"], segment["text"] = kept, "".join(word[2] for word in kept).strip()
    return segment


def unheard(segments, quiet, duration):
    """有人声的音量、却一个字都没转出来的地方。重说一遍的话常被吞掉，长时间没人说话以后也会整段漏掉。"""
    words = tighten([w for s in segments for w in s["words"] if plain(w[2])], quiet)
    blocked = sorted([*quiet, *((a - 0.1, b + 0.1) for a, b, _ in words)])
    holes, at = [], 0.0
    for a, b in [*blocked, (duration, duration)]:
        if a - at >= 0.4:
            holes.append((round(at, 2), round(a, 2)))
        at = max(at, b)
    merged = []
    for a, b in holes:
        if merged and a - merged[-1][1] < 0.6:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return merged


def transcribe(video, args, start=None, end=None, temperature=TRIES, fill=True):
    """返回 ([{start, end, text, words:[[起, 止, 字]]}], 还是没转出来的区间)，时间是原片时间。"""
    import numpy
    ear, offset = Ear(args), start or 0.0
    with TemporaryDirectory(prefix="allin-asr-") as folder:
        wav = Path(folder) / "audio.wav"
        cut = (["-ss", f"{start:.3f}"] if start else []) + (["-t", f"{end - offset:.3f}"] if end else [])
        run("ffmpeg", "-v", "error", *cut, "-i", video, "-map", "0:a:0", "-vn", "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1", wav)
        with wave.open(str(wav)) as source:  # 自己读成数组再传，避开部分 PyAV 版本打不开文件的问题
            samples = numpy.frombuffer(source.readframes(source.getnframes()), numpy.int16).astype(numpy.float32) / 32768
        segments, missed = [drop_loops(s) for s in ear.hear(samples, 0.0, temperature)], []
        duration = len(samples) / 16000
        quiet = pauses(wav, duration) if fill else None
        if quiet is not None:
            segments = [s for s in segments if not made_up(s, quiet)]
            for _ in range(2):  # 补一遍以后可能还剩一小截，再看一次
                missed = []
                for a, b in unheard(segments, quiet, duration):
                    begin = max(0.0, a - 0.2)
                    again = [s for s in ear.hear(samples[int(begin * 16000):int((b + 0.2) * 16000)], begin, follow=False)
                             if s["sure"] and plain(s["text"]) and not made_up(s, quiet) and not BOILERPLATE.search(s["text"])]
                    if again:
                        segments += [dict(s, filled=True) for s in again]
                    else:
                        missed.append((round(a + offset, 2), round(b + offset, 2)))
                segments.sort(key=lambda s: s["start"])
    for segment in segments:
        segment.pop("sure")
        for key in ("start", "end"):
            segment[key] = round(segment[key] + offset, 3)
        segment["words"] = [[round(a + offset, 3), round(b + offset, 3), word] for a, b, word in segment["words"]]
    return segments, missed


def load_terms(path):
    """术语表。JSON：{"常错的写法": "正确写法"}；或者文本，一行一条「常错的写法 => 正确写法」。"""
    if path is None:
        return {}
    if not path.is_file():
        raise ToolError(f"没有这个术语表：{path}。第一期还没有就去掉 --terms，或者从 templates/术语表.example.json 复制一份")
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() != ".json":
        pairs = (line.split("=>", 1) for line in text.splitlines() if "=>" in line and not line.lstrip().startswith("#"))
        return {wrong.strip(): right.strip() for wrong, right in pairs if wrong.strip()}
    terms = json.loads(text)
    if not isinstance(terms, dict):
        raise ToolError("术语表要写成 {\"错的写法\": \"对的写法\"}")
    return terms


def fix_terms(text, terms):
    for wrong in sorted(terms, key=len, reverse=True):
        text = text.replace(wrong, terms[wrong])
    return text


def tidy(text):
    """转写常给半角逗号和小号标点，挨着中文时换成全角。"""
    text = text.translate(FULL)
    return re.sub(r"(?<=[\u4e00-\u9fff])\s*([,!?;:])\s*|([,!?;:])(?=[\u4e00-\u9fff])", lambda m: HALF[m[1] or m[2]], text)


STARTERS = ("然后", "但是", "不过", "因为", "所以", "就是", "而且", "如果", "其实", "后来", "结果", "或者", "而是", "还是", "这个", "那", "我", "你", "它")
ENDERS = "的了吗呢吧嘛着过个时后里上"  # 在这些字后面断，比断在一个词中间好
FILLER = re.compile(r"(?:^|(?<=[，。！？；：,]))(?:[呃嗯额]+[，,、。\s]*)+")


def merge_words(words):
    """转写会把 π0.5、28.5%、0.105 拆成几个词，先合回去，断行才不会从中间拆开。"""
    merged = []
    for start, end, text in words:
        if merged and glued(merged[-1][2], text):
            gap, left = start - merged[-1][1], merged[-1][2]
            numbers = left[-1:].isdigit() and text[:1].isdigit()        # 「2300 4000」是两个数，不是一个
            decimal = left[-1:] == "." and left[-2:-1].isdigit() and text[:1].isdigit()  # 「0.」「105」中间想了一下，还是一个数
            if gap <= (0.05 if numbers else 1.5 if decimal else 0.5):
                merged[-1] = [merged[-1][0], end, merged[-1][2] + text]
                continue
        merged.append([start, end, text])
    return merged


def split_words(words, limit, pause):
    """一句超过字数上限时，挑停顿、标点或连接词的位置断开，各段尽量一样长。"""
    total = length("".join(w[2] for w in words).strip().strip(PUNCTUATION))  # 行首行尾的标点会去掉，不算字数
    if total <= limit or len(words) < 2:
        return [words]
    best, done = None, 0
    for i in range(1, len(words)):
        done += length(words[i - 1][2])
        left, right = words[i - 1][2].rstrip(), words[i][2].lstrip()
        if glued(words[i - 1][2], words[i][2]) and words[i][0] - words[i - 1][1] <= pause:
            continue
        pieces = max(2, math.ceil(total / limit))
        ideal = min((total * k / pieces for k in range(1, pieces)), key=lambda x: abs(x - done))
        score = abs(done - ideal)
        score -= 6 if left[-1:] in PUNCTUATION else 0
        score -= 5 if words[i][0] - words[i - 1][1] > pause / 2 else 0
        score -= 2.5 if right.startswith(STARTERS) else 1.5 if left[-1:] in ENDERS else 0
        if best is None or score < best[0]:
            best = (score, i)
    if best is None:
        return [words]
    return split_words(words[:best[1]], limit, pause) + split_words(words[best[1]:], limit, pause)


def build_cues(segments, terms, limit, pause, quiet=()):
    """先按转写给的句子和停顿分开，长句再断行。一句话中间想了一下，不拆成两条；停得很久才拆。
    quiet 是按音量找的停顿：转写给的字时间会把停顿算进字里，先收紧才看得出在哪断。"""
    cues = []
    for segment in segments:
        words = merge_words(tighten(segment["words"], quiet) or [[segment["start"], segment["end"], segment["text"]]])
        groups = [[words[0]]]
        for word in words[1:]:
            if word[0] - groups[-1][-1][1] > (pause if groups[-1][-1][2].rstrip()[-1:] in PUNCTUATION else max(pause, 1.2)):
                groups.append([])
            groups[-1].append(word)
        for group in groups:
            for part in split_words(group, limit, pause):
                shown = FILLER.sub("", tidy(fix_terms("".join(w[2] for w in part), terms)).strip()).strip(PUNCTUATION).strip()
                if shown:
                    last = part[-1]
                    cues.append([part[0][0], min(last[1], last[0] + 0.5 + 0.35 * length(last[2])), shown])  # 转写常把最后一个字拖进停顿里
    cues.sort()
    for current, following in zip(cues, cues[1:]):
        current[1] = min(max(current[1], current[0] + 0.3), following[0])
    return [cue for cue in cues if cue[1] > cue[0]]


def command_run(args):
    video = args.video.resolve(strict=True)
    if args.end is not None and args.end <= (args.start or 0):
        raise ToolError("--end 要大于 --start")
    terms = load_terms(args.terms)
    args.out.mkdir(parents=True, exist_ok=True)
    partial = args.start is not None or args.end is not None
    stem = video.stem + (f"_{args.start or 0:g}-{'末尾' if args.end is None else format(args.end, 'g')}" if partial else "")
    names = [stem + suffix for suffix in (".转写.json", ".srt", ".文稿.txt")]
    if not args.retry and not args.force:
        for name in names:  # 字幕多半人工改过，重跑不能悄悄盖掉
            if (args.out / name).exists():
                raise ToolError(f"{args.out / name} 已经有了，可能改过。换个 --out，或者加 --force 覆盖。")
    attempts = [0.0, 0.2] if args.retry else [TRIES]  # 再高就开始编了
    results = [transcribe(video, args, args.start, args.end, temperature, fill=not args.retry) for temperature in attempts]
    if args.retry:
        for temperature, (segments, _) in zip(attempts, results):
            print(f"--- 温度 {temperature}")
            for s in segments:
                print(f"{s['start']:8.2f} {s['end']:8.2f}  {fix_terms(s['text'], terms)}")
        return
    segments, missed = results[0]
    cues = build_cues(segments, terms, args.max_chars, args.pause, pauses(video, 1e9) or [])
    write = lambda name, text: (args.out / name).write_text(text, encoding="utf-8", newline="\n")
    write(names[0], json.dumps(segments, ensure_ascii=False, indent=1) + "\n")
    write(names[1], to_srt(cues))
    write(names[2], "".join(f"[{s['start']:.1f}] {fix_terms(s['text'], terms)}\n" for s in segments))
    print(json.dumps({"segments": len(segments), "subtitle_lines": len(cues), "out": str(args.out.resolve()),
                      "filled": [[s["start"], s["end"], s["text"]] for s in segments if s.get("filled")],
                      "still_unheard": missed}, ensure_ascii=False))
    if missed:
        print("still_unheard 里的地方有声音但转不出字：可能是杂音，也可能是没听清的话。用 --start --end --retry 再试，还不行就列给用户听。", file=sys.stderr)


def command_fix(args):
    terms, changed = load_terms(args.terms), []
    cues = read_srt(args.srt)
    for i, (start, end, text) in enumerate(cues):
        fixed = fix_terms(text, terms)
        if fixed != text:
            changed.append({"time": round(start, 2), "was": text, "now": fixed})
            cues[i] = (start, end, fixed)
    args.srt.write_text(to_srt(cues), encoding="utf-8", newline="\n")
    print(json.dumps({"srt": str(args.srt.resolve()), "changed": changed}, ensure_ascii=False, indent=1))


def spoken_text(segments, terms):
    """把转写摊平成一串字和每个字的时间，术语表先替换好。"""
    raw, times = "", []
    for segment in segments:
        for a, b, word in merge_words(segment["words"] or [[segment["start"], segment["end"], segment["text"]]]):
            raw += word
            times += [a + (b - a) * i / max(1, len(word)) for i in range(len(word))]
    for wrong in sorted(terms, key=len, reverse=True):
        at = raw.find(wrong) if wrong else -1
        while at >= 0:
            times[at:at + len(wrong)] = [times[at]] * len(terms[wrong])
            raw = raw[:at] + terms[wrong] + raw[at + len(wrong):]
            at = raw.find(wrong, at + len(terms[wrong]))
    text, positions = plain_positions(raw)
    return text, [times[i] for i in positions]


def command_compare(args):
    """重新转写一遍，和字幕逐字比对。多出来、少掉的字都列时间点。AI 听不了声音，这一步就是它的耳朵。"""
    video = args.video.resolve(strict=True)
    terms = load_terms(args.terms)
    cuts = []
    if args.timeline:
        cuts = [row["start"] for row in json.loads(args.timeline.read_text(encoding="utf-8-sig"))][1:]
    heard, times = spoken_text(transcribe(video, args)[0], terms)
    written, cue_times = "", []
    for a, b, text in read_srt(args.srt):
        clean = plain(text)
        written += clean
        cue_times += [a + (b - a) * i / len(clean) for i in range(len(clean))]
    matcher = difflib.SequenceMatcher(None, written, heard, autojunk=False)
    rows = []
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            continue
        at = times[j1] if j2 > j1 else cue_times[i1] if i1 < len(cue_times) else times[-1] if times else 0
        near = min((abs(at - cut) for cut in cuts), default=99)
        rows.append({"time": round(at, 2), "subtitle": written[i1:i2], "heard": heard[j1:j2], "near_cut": near <= 0.8,
                     "context": written[max(0, i1 - 6):i1] + "【" + written[i1:i2] + "】" + written[i2:i2 + 6]})
    args.out.mkdir(parents=True, exist_ok=True)
    report = {"match_ratio": round(matcher.ratio(), 4), "differences": rows}
    (args.out / f"字幕比对_{video.stem}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n",
                                        encoding="utf-8", newline="\n")
    near = [row for row in rows if row["near_cut"]]
    print(f"一致率 {report['match_ratio']:.1%}，{len(rows)} 处不同" + (f"，其中 {len(near)} 处在剪点旁边，先看这些" if cuts else "") + "。")
    print("字幕里有、没听到的：可能剪点吃了字，也可能是剪掉的话还留在字幕里。听到、字幕里没有的：漏字，或者多剪进来半句。转写自己也会听错，拿不准的列给用户听。")
    for title, part in (("剪点旁边", near), ("其他", [row for row in rows if not row["near_cut"]])):
        if part and cuts:
            print(f"-- {title}")
        for row in part:
            print(f"{row['time']:8.2f}s  字幕「{row['subtitle']}」 听到「{row['heard']}」  …{row['context']}…")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("video", type=Path)
    shared.add_argument("--out", type=Path, required=True, help="结果放哪个文件夹")
    shared.add_argument("--model", default="small", help="small、medium、large-v3-turbo 或模型文件夹，默认 small")
    shared.add_argument("--backend", choices=("auto", "mlx", "faster"), default="auto")
    shared.add_argument("--device", choices=("cpu", "cuda", "auto"), default="cpu", help="只对 faster-whisper 有用，默认 cpu")
    shared.add_argument("--language", default="zh")
    shared.add_argument("--prompt", default="", help="本期会出现的术语和人名，逗号隔开，能少错很多")
    shared.add_argument("--terms", type=Path, help="术语替换表，.json 或者一行一条「错 => 对」的 .txt")
    transcript = commands.add_parser("run", parents=[shared], help="转写并出字幕")
    transcript.add_argument("--start", type=float)
    transcript.add_argument("--end", type=float)
    transcript.add_argument("--retry", action="store_true", help="听不清的一小段：用两种设置各转一遍，只打印，不写文件")
    transcript.add_argument("--force", action="store_true", help="覆盖已有的字幕和文稿")
    transcript.add_argument("--max-chars", type=int, default=17, help="字幕每行最多几个字，竖版默认 17，横版可写 19")
    transcript.add_argument("--pause", type=float, default=0.45, help="停顿超过多少秒就换一条字幕")
    transcript.set_defaults(handler=command_run)
    fix = commands.add_parser("fix", help="用术语表改已经有的字幕，不重新转写")
    fix.add_argument("srt", type=Path)
    fix.add_argument("--terms", type=Path, required=True)
    fix.set_defaults(handler=command_fix)
    compare = commands.add_parser("compare", parents=[shared], help="成片重新转写，和字幕比对")
    compare.add_argument("--srt", type=Path, required=True)
    compare.add_argument("--timeline", type=Path, help="rough_cut.py 出的时间线，写了就把剪点旁边的不同排在最前")
    compare.set_defaults(handler=command_compare)
    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main_guard(main)
