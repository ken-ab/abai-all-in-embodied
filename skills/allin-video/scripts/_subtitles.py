"""字幕和逐字时间：读写 SRT，按剪点重排，只留下片子里真的说出来的字。"""
from __future__ import annotations

from _common import ToolError
from _text import PUNCTUATION, length, plain_positions, wrap

import difflib
import json
import re

SRT_TIME = r"(\d{2,}:\d{2}:\d{2}[,.]\d{3})"
SRT_RANGE = re.compile(rf"^{SRT_TIME}\s+-->\s+{SRT_TIME}(?:[ \t]+.*)?$")
WORD_SLACK = 0.04     # 逐字时间按音量收紧过以后，贴着剪点的字再放宽这么多
GUESS_SLACK = 0.35    # 没有逐字时间、按字数平均估的，放得更宽
SHORTEST = 0.5        # 一条字幕至少留这么久
SCRAP = 0.9           # 剪完只剩这么短的碎条，和挨着的拼成一条


def seconds(stamp):
    hours, minutes, rest = stamp.replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(rest)


def srt_stamp(ms):
    whole, ms = divmod(ms, 1000)
    minutes, whole = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{whole:02},{ms:03}"


def read_srt(path):
    cues = []
    for block in re.split(r"\n[ \t]*\n", path.read_text(encoding="utf-8-sig").strip()):
        lines = block.splitlines()
        if not lines:
            continue
        if lines[0].strip().isdigit():
            lines.pop(0)
        time = SRT_RANGE.fullmatch(lines[0].strip()) if lines else None
        if not time or len(lines) < 2:
            raise ToolError(f"{path} 里有一段字幕格式不对：{block[:60]}")
        start, end = map(seconds, time.groups())
        if end <= start:
            raise ToolError(f"{path} 里有一段字幕的结束时间不晚于开始时间：{block[:60]}")
        cues.append((start, end, "\n".join(lines[1:])))
    return sorted(cues)


def to_srt(cues):
    return "\n\n".join(f"{i}\n{srt_stamp(round(a * 1000))} --> {srt_stamp(round(b * 1000))}\n{text}"
                       for i, (a, b, text) in enumerate(cues, 1)) + "\n"


def read_words(path):
    """transcribe.py 存的逐字时间，摊平成 [[起, 止, 字]]。"""
    words = [[float(a), float(b), str(text)] for segment in json.loads(path.read_text(encoding="utf-8-sig")) for a, b, text in segment["words"]]
    return sorted(words, key=lambda w: w[0])


def tighten(words, ranges):
    """转写常把停顿算进字里：一句话的头一个字提前开始，末一个字拖得很长。按音量把每个字收到真有声音的那一截。"""
    tight = []
    for start, end, text in words:
        loud, at = [], start
        for a, b in ranges:
            if b <= at or a >= end:
                continue
            if a > at:
                loud.append((at, a))
            at = max(at, b)
        if at < end:
            loud.append((at, end))
        a, b = max(loud, key=lambda part: part[1] - part[0], default=(start, start))
        if b - a < 0.04:  # 整个字标在停顿里：挪到离它近的那一头
            inside = next(((x, y) for x, y in ranges if x <= (start + end) / 2 <= y), None)
            a, b = (start, end) if inside is None else (inside[1], inside[1] + 0.05) if inside[1] - end <= start - inside[0] else (inside[0] - 0.05, inside[0])
        tight.append([a, b, text])
    return tight


def char_times(cue, words):
    """给一条字幕的每个字标上原片里说它的时间。字幕改过错字也行：对得上的字用逐字时间，对不上的夹在中间估。
    返回 ([每个字的 (起, 止) 或 None]，是不是真有逐字时间)。标点和空格是 None。"""
    start, end, text = cue
    written, positions = plain_positions(text)
    times = [None] * len(text)
    heard, spans = "", []
    for a, b, word in words:
        if b < start - 0.6 or a > end + 0.6:
            continue
        clean, _ = plain_positions(word)
        heard += clean
        spans += [(a + (b - a) * i / len(clean), a + (b - a) * (i + 1) / len(clean), (a, b)) for i in range(len(clean))]
    found = [None] * len(written)
    for block in difflib.SequenceMatcher(None, written, heard, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            found[block.a + k] = spans[block.b + k]
    real = bool(written) and sum(f is not None for f in found) >= 0.4 * len(written)
    if not real:
        found = [None] * len(written)
    i = 0
    while i < len(found):
        if found[i] is not None:
            i += 1
            continue
        j = i
        while j < len(found) and found[j] is None:
            j += 1
        left = found[i - 1][1] if i else min(start, found[j][0]) if j < len(found) else start
        right = found[j][0] if j < len(found) else max(end, left)
        right = max(right, left)
        for k in range(i, j):
            a, b = left + (right - left) * (k - i) / (j - i), left + (right - left) * (k - i + 1) / (j - i)
            found[k] = (a, b, (a, b))
        i = j
    for position, time in zip(positions, found):
        times[position] = time
    return times, real


def within(span, start, end):
    """这个字算不算在保留段里说了：一半以上在里面；拖长音的，留到 0.2 秒也算。"""
    overlap, duration = min(span[1], end) - max(span[0], start), span[1] - span[0]
    return overlap >= 0.5 * duration or (duration > 0.4 and overlap >= 0.2)


def whole_words(text, times, kept):
    """逐字时间会差一两个字：不单独掐掉一个字，也不留孤零零一个字。后面跟着标点的单字（「呃，」「我，」）是单独说的，该掐就掐。"""
    spoken = [i for i, time in enumerate(times) if time is not None]
    flags = [i in kept for i in spoken]
    for value in (False, True):
        start = 0
        while start < len(flags):
            stop = start
            while stop < len(flags) and flags[stop] == flags[start]:
                stop += 1
            alone = not value and (text[spoken[start]] in "呃嗯额" or text[spoken[start] + 1:spoken[start] + 2] in tuple(PUNCTUATION))
            if flags[start] is value and stop - start == 1 and len(flags) > 2 and not alone:
                flags[start] = not value
            start = stop
    return {i for i, flag in zip(spoken, flags) if flag}


def shown_text(text, times, kept):
    """只留 kept 里的字；标点和空格跟着两边的字走，中间被剪掉一截的地方不留标点。"""
    spoken = [i for i, time in enumerate(times) if time is not None]
    if kept.issuperset(spoken):
        return text
    after = {i: j for i, j in zip(spoken, spoken[1:])}
    out, previous = "", None
    for i, char in enumerate(text):
        if times[i] is not None:
            if i in kept:
                if previous is not None and after.get(previous) != i and (out[-1:] + char).isascii() and (out[-1:] + char).isalnum():
                    out += " "  # 英文单词隔着剪点接在一起，补个空格
                out, previous = out + char, i
        elif previous is not None and after.get(previous) in kept and all(times[k] is None for k in range(previous + 1, i + 1)):
            out += char
    return out.strip().strip(PUNCTUATION).strip()


def join_scraps(rows, limit=16):
    """停顿剪掉以后，一句话会剩下几条半秒的碎字幕。挨着的拼起来；原来有逗号的地方补回逗号，原来说完一句的不拼。
    中间没剪过的不动，那是转写或者人特意分开的。"""
    joined = []
    for row in rows:
        last = joined[-1] if joined else None
        short = {"": SCRAP, "，": 0.65}.get(last["stop"], 0) if last else 0
        gap = row["a"] - last["b"] if last else 9
        pause_cut = last and last["source"] == row["source"] and row["from"] - last["to"] - gap > 0.15
        if pause_cut and min(last["b"] - last["a"], row["b"] - row["a"]) < short and gap < 0.35 and row["b"] - last["a"] < 4:
            text = last["text"] + (last["stop"] or (" " if (last["text"][-1] + row["text"][0]).isascii() else "")) + row["text"]
            if length(text) <= limit:
                last.update(text=text, b=row["b"], to=row["to"], stop=row["stop"], was=last["was"] + " ／ " + row["was"] if row["was"] != last["was"] else last["was"])
                continue
        joined.append(dict(row))
    return joined


def map_cues(clips, fps, cues_of, words_of):
    """原片时间轴的字幕 → 成片时间轴，只留保留段里说出来的字。clips 的每一段有 source、start、end、speed、frames。
    返回 (字幕, 被剪点碰过的条目)。后者要给人看一眼。"""
    pieces, offset, known = [], 0, {}
    for clip in clips:
        kept_end = min(clip.end, clip.start + clip.frames / fps * clip.speed)
        for number, cue in enumerate(cues_of(clip.source)):
            left, right = max(cue[0], clip.start), min(cue[1], kept_end)
            if right <= left:
                continue
            key = (clip.source, number)
            if key not in known:
                known[key] = char_times(cue, words_of(clip.source))
            times, real = known[key]
            slack = WORD_SLACK if real else GUESS_SLACK
            # 按转写给的词判断：一个词要么整个留，要么整个去，不留半个。
            kept = {i for i, time in enumerate(times) if time and within(time[2], clip.start - slack, kept_end + slack)}
            if not kept:
                continue
            if len(kept) < sum(time is not None for time in times):
                left = max(left, times[min(kept)][0] - 0.05)
                right = max(min(right, times[max(kept)][1] + 0.1), min(left + 0.2, kept_end))
            if right > left:
                at = lambda moment: offset / fps + (moment - clip.start) / clip.speed
                pieces.append({"a": at(left), "b": at(right), "key": key, "kept": kept, "cue": cue[2], "from": left, "to": right})
        offset += clip.frames
    total, merged = offset / fps, []
    for piece in sorted(pieces, key=lambda row: row["a"]):
        last = merged[-1] if merged else None
        # 同一句被剪掉中间一截：接回一条。同一段故意放两遍的（时间往回走了）不接。
        if last and last["key"] == piece["key"] and piece["from"] >= last["to"] - 0.3 and piece["a"] - last["b"] <= 0.7:
            last["kept"], last["b"], last["to"] = last["kept"] | piece["kept"], max(last["b"], piece["b"]), piece["to"]
        else:
            merged.append(piece)
    rows = []
    for i, piece in enumerate(merged):
        times = known[piece["key"]][0]
        text = shown_text(piece["cue"], times, whole_words(piece["cue"], times, piece["kept"]))
        if not text:
            continue
        following = merged[i + 1]["a"] if i + 1 < len(merged) else total
        end = min(max(piece["b"], piece["a"] + SHORTEST), max(following, piece["a"] + 0.05), total)  # 太短的往后留，留到下一条开始
        if end > piece["a"]:
            said = times[max(piece["kept"])][2]
            mark = next((word[2].rstrip()[-1:] for word in words_of(piece["key"][0]) if (word[0], word[1]) == said), "")
            stop = "" if mark not in tuple(PUNCTUATION) else "，" if mark in "，,、" else "。"
            rows.append({"a": piece["a"], "b": end, "text": text, "was": piece["cue"], "stop": stop, "cut": text != piece["cue"],
                         "source": piece["key"][0], "from": piece["from"], "to": piece["to"]})
    touched = [{"time": round(row["a"], 2), "was": row["was"], "now": row["text"]} for row in rows if row["cut"]]
    return [(row["a"], row["b"], row["text"]) for row in join_scraps(rows)], touched


def map_words(clips, fps, words_of):
    """成片时间轴的逐字表：[{"start", "end", "text"}]。卡片要「说到哪亮到哪」，就从这里查。"""
    rows, offset = [], 0
    for clip in clips:
        for a, b, text in words_of(clip.source):
            if within((a, b), clip.start - WORD_SLACK, clip.end + WORD_SLACK):
                at = lambda t: round(offset / fps + (min(max(t, clip.start), clip.end) - clip.start) / clip.speed, 3)
                rows.append({"start": at(a), "end": at(b), "text": text})
        offset += clip.frames
    return rows


def short_issues(cues, limit, duration):
    """字幕里机器能看出来的问题，自检用。"""
    issues, previous = [], None
    for start, end, text in cues:
        longest = max(length(part) for line in text.splitlines() for part in wrap(line, limit))  # 合成时会自动折成两行，折完还超的才算
        if longest > limit:
            issues.append(f"{start:.2f}s 一行 {longest:g} 个字，超过 {limit}：{text.splitlines()[0][:24]}")
        if end > duration + 0.05:
            issues.append(f"{start:.2f}s 的字幕结束在片尾之后")
        if end - start < 0.3:
            issues.append(f"{start:.2f}s 只显示 {end - start:.2f} 秒，一闪就没：{text[:24]}")
        elif length(text) / (end - start) > 14:
            issues.append(f"{start:.2f}s 每秒 {length(text) / (end - start):.0f} 个字，来不及看，多半混进了剪掉的话：{text[:24]}")
        if previous:
            if start < previous[1] - 0.02:
                issues.append(f"{start:.2f}s 和上一条字幕重叠")
            if re.search(r"\d\.?$", previous[2]) and re.match(r"[.\d]", text) and start - previous[1] < 0.3:
                issues.append(f"{start:.2f}s 像是把一个数字拆成了两条：「{previous[2][-8:]}」「{text[:8]}」")
        previous = (start, end, text)
    return issues
