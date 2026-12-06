"""把粗剪、图卡、插画面和字幕合成一条片子。没有剪映工程也能出片；有剪辑器时可以不用它。

  python compose.py 合成.json --frame 3.5,12,40 --out 试看/      先看单帧，版面对了再出整片
  python compose.py 合成.json --output 合成.mp4

合成.json（路径相对这个文件，时间是成片里的秒数）：
{
  "video": "tmp/粗剪.mp4",
  "srt": "tmp/粗剪.srt",
  "layout": [
    {"from": 0,    "mode": "frame"},                 真人缩成带白边的竖框，下方放大字贴纸
    {"from": 4.2,  "mode": "full", "zoom": 1.08},    全屏真人；zoom 是推近，三种版面都能用
    {"from": 10.0, "mode": "card"},                  背景虚化，人缩成小窗，中间放卡片
    {"from": 18.5, "mode": "full"}
  ],
  "inserts":  [{"file": "实验.mp4", "from": 22, "to": 27, "start": 3.0, "speed": 8, "label": "8 倍速"},
               {"file": "俯视.mp4", "from": 30, "to": 34, "pip": {"file": "腕视.mp4", "start": 1.0}}],
  "overlays": [{"file": "卡片/步骤.mov", "from": 10.2, "to": 18.2},
               {"file": "卡片/大字.png", "from": 0.2, "to": 2.0}],
  "transition": 0.3,                                 可选：换版面时真人缩放过去用多久，写 0 就硬切
  "subtitle_bottom": {"frame": 600}                  可选：字幕底边离画面底部多少，给大字让位
}
插画面：横屏的默认裁成 4:3 放中间，"fit": "full" 整条放进去，"focus": 0.3 裁的时候往左边靠（0 最左，1 最右）。
"pip" 是第二个机位，缩在右下角。也可以放图片。
图卡用 render_overlay.py 出，画布和成片一样大，不用写位置。字幕会另存一份在成片旁边。出片后再用 finish_audio.py 处理声音。
"""
from __future__ import annotations

from _common import (FrameSink, ToolError, count_frames, ffprobe, graph_option, main_guard, new_file, run, sdr_filter, to_bt709, video_stream)
from _subtitles import read_srt
from _text import length, wrap
from rough_cut import display_ratio, rate

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

W, H = 1080, 1920
SAFE_TOP, SAFE_BOTTOM = 200, 1670
# 真人放在屏幕哪里、圆角、白边；crop 是从原画面取哪一块。数值来自一期视频的三轮返修。
WINDOW = {"full": {"x": 0, "y": 0, "w": W, "h": H, "crop": (0, 0, W, H), "r": 0, "border": 0},
          "frame": {"x": 129, "y": 206, "w": 822, "h": 1462, "crop": (0, 0, W, H), "r": 44, "border": 6},
          "card": {"x": 385, "y": 1080, "w": 310, "h": 434, "crop": (0, 24, W, 1512), "r": 30, "border": 6}}
SUBTITLE_FROM_BOTTOM = {"full": 400, "frame": 540, "card": 300, "insert": 400}
# 左右边距。右边留得多，字幕往左让 40，躲开点赞那一列；卡片模式小窗在正中，字幕也放正中。
SUBTITLE_SIDE = {"full": (50, 130), "frame": (50, 130), "card": (90, 90), "insert": (50, 130)}
BLUR = "scale=270:480,gblur=sigma=18,scale=1080:1920:flags=bicubic,eq=brightness=-0.18:saturation=0.8"  # 虚到看不出五官
STILL = (".png", ".webp", ".jpg", ".jpeg")
RGB_TO_709 = "scale=out_color_matrix=bt709:out_range=tv,format=yuva420p"  # 不写清楚，图卡的黄色会偏


def subtitle_font(name):
    return name or {"win32": "Microsoft YaHei", "darwin": "PingFang SC"}.get(sys.platform, "Noto Sans CJK SC")


def number(entry, key, default=None):
    value = entry.get(key, default)
    if value is None:
        raise ToolError(f"缺少 {key}：{json.dumps(entry, ensure_ascii=False, default=str)}")
    return float(value)


# ------------------------------------------------------------------ 读 合成.json，时间全换成帧号
def open_media(entry, base, needed, warnings):
    """插画面或第二机位。素材不够长要说出来：起点超出就停下，长度不够提醒会停在最后一帧。"""
    entry["file"] = (base / entry["file"]).resolve(strict=True)
    entry["start"], entry["speed"] = number(entry, "start", 0), number(entry, "speed", 1)
    if not 0.1 <= entry["speed"] <= 100 or entry["start"] < 0:
        raise ToolError(f"{entry['file'].name} 的 start 或 speed 不对")
    entry["still"] = entry["file"].suffix.lower() in STILL
    info = ffprobe(entry["file"])
    entry["stream"] = video_stream(info, entry["file"].name)
    entry["ratio"] = display_ratio(entry["stream"])
    if entry["still"]:
        return
    total = float(entry["stream"].get("duration") or info["format"]["duration"])
    if entry["start"] >= total:
        raise ToolError(f"{entry['file'].name} 只有 {total:.1f} 秒，start 写了 {entry['start']}")
    short = entry["start"] + needed * entry["speed"] - total
    if short > 0.1:
        warnings.append(f"{entry['file'].name} 不够长，最后 {short / entry['speed']:.1f} 秒会停在最后一帧")


def load(path):
    plan = json.loads(path.read_text(encoding="utf-8-sig"))
    base, warnings = path.parent, []
    plan["video"] = (base / plan["video"]).resolve(strict=True)
    plan["srt"] = (base / plan["srt"]).resolve(strict=True) if plan.get("srt") else None
    stream = video_stream(ffprobe(plan["video"]), plan["video"])
    if (stream["width"], stream["height"]) != (W, H):
        raise ToolError(f"底片要是 {W}×{H}，现在是 {stream['width']}×{stream['height']}。先用 rough_cut.py 出")
    fps = plan["fps"] = round(rate(stream["avg_frame_rate"]))
    total = plan["frames"] = count_frames(plan["video"])
    plan["duration"] = total / fps
    frame = lambda seconds: round(seconds * fps)
    glide = frame(number(plan, "transition", 0.3))
    if not 0 <= glide <= fps:
        raise ToolError("transition 要在 0–1 秒之间")
    layout = sorted(plan.get("layout") or [{"from": 0, "mode": "full"}], key=lambda entry: number(entry, "from"))
    if frame(number(layout[0], "from")) > 0:
        raise ToolError("layout 的第一段要从 0 开始")
    rows = []
    for entry, following in zip(layout, [*layout[1:], None]):
        mode, zoom = entry.get("mode"), number(entry, "zoom", 1)
        if mode not in WINDOW:
            raise ToolError(f"layout 的 mode 只能是 full、frame、card：{entry}")
        if not 1 <= zoom <= 1.5:
            raise ToolError(f"zoom 要在 1–1.5 之间：{entry}")
        a = frame(number(entry, "from"))
        b = min(total, frame(number(following, "from"))) if following else total
        if b > a:
            before = rows[-1] if rows else None
            moves = before and before["mode"] != mode
            rows.append({"a": a, "b": b, "mode": mode, "zoom": zoom, "before": before, "glide": min(glide, (b - a) // 2) if moves else 0})
    plan["layout"] = rows
    plan["subtitle_bottom"] = {**SUBTITLE_FROM_BOTTOM, **{k: int(v) for k, v in (plan.get("subtitle_bottom") or {}).items()}}
    if set(plan["subtitle_bottom"]) != set(SUBTITLE_FROM_BOTTOM):
        raise ToolError("subtitle_bottom 里只能写 full、frame、card、insert")
    for group in ("inserts", "overlays"):
        for entry in plan.setdefault(group, []):
            name = entry["file"]
            if not 0 <= number(entry, "from") < number(entry, "to"):
                raise ToolError(f"{name} 的 from、to 不对")
            entry["a"], entry["b"] = frame(number(entry, "from")), min(total, frame(number(entry, "to")))
            if entry["a"] >= total:
                raise ToolError(f"{name} 从 {entry['from']} 秒开始，片子只有 {plan['duration']:.2f} 秒")
            if group == "overlays":
                entry["file"] = (base / name).resolve(strict=True)
                info = ffprobe(entry["file"])
                entry["still"] = entry["file"].suffix.lower() in STILL
                entry["length"] = 0 if entry["still"] else float(info["format"]["duration"])
                entry["rgb"] = not video_stream(info, entry["file"].name)["pix_fmt"].startswith("yuv")
                continue
            open_media(entry, base, (entry["b"] - entry["a"]) / fps, warnings)
            if entry.get("fit", "4:3") not in ("4:3", "full"):
                raise ToolError(f"{entry['file'].name} 的 fit 只能写 4:3 或 full")
            if not 0 <= number(entry, "focus", 0.5) <= 1:
                raise ToolError(f"{entry['file'].name} 的 focus 要在 0–1 之间")
            if entry.get("pip"):
                open_media(entry["pip"], base, (entry["b"] - entry["a"]) / fps, warnings)
    plan["inserts"].sort(key=lambda entry: entry["a"])
    for one, other in zip(plan["inserts"], plan["inserts"][1:]):
        if other["a"] < one["b"]:
            raise ToolError(f"插画面 {one['file'].name} 和 {other['file'].name} 时间重叠")
    plan["warnings"] = warnings
    return plan


# ------------------------------------------------------------------ 字幕
def mode_at(plan, n):
    if any(entry["a"] <= n < entry["b"] for entry in plan["inserts"]):
        return "insert"
    return next((entry["mode"] for entry in plan["layout"] if entry["a"] <= n < entry["b"]), "full")


def ass_time(t):
    centis = max(0, round(t * 100))
    return f"{centis // 360000}:{centis // 6000 % 60:02d}:{centis // 100 % 60:02d}.{centis % 100:02d}"


def write_ass(plan, path, font, limit):
    fps = plan["fps"]
    styles = "".join(
        f"Style: {mode},{font},56,&H00FFFFFF,&H00FFFFFF,&H00141414,&H64000000,1,0,0,0,100,100,1,0,1,6,2,2,"
        f"{SUBTITLE_SIDE[mode][0]},{SUBTITLE_SIDE[mode][1]},{margin},1\n" for mode, margin in plan["subtitle_bottom"].items())
    edges = sorted({x / fps for entry in plan["layout"] + plan["inserts"] for x in (entry["a"], entry["b"])})
    events = []
    for start, end, text in read_srt(plan["srt"]):
        end = min(end, plan["duration"])
        lines = wrap(" ".join(text.split()).replace("{", "（").replace("}", "）"), limit)
        small = "{\\fs50}" if max(map(length, lines)) > 13 else ""  # 长行缩一点，免得最后一个字碰到按钮
        # 跨版面的字幕拆开，跟着版面换位置
        cuts = [start] + [x for x in edges if start + 0.05 < x < end - 0.05] + [end]
        for a, b in zip(cuts, cuts[1:]):
            if b > a:
                mode = mode_at(plan, int((a + b) / 2 * fps))
                margin = plan["subtitle_bottom"]["card"] - 48 if mode == "card" and len(lines) > 1 else 0  # 两行时往下让，不碰人像小窗；0 表示用样式里的值
                events.append(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},{mode},,0,0,{margin},,{small}" + "\\N".join(lines))
    path.write_text(
        f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nWrapStyle: 2\nScaledBorderAndShadow: yes\nYCbCr Matrix: TV.709\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        f"MarginR, MarginV, Encoding\n{styles}\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text\n" + "\n".join(events) + "\n", encoding="utf-8-sig", newline="\n")


def label_ass(text, font):
    """插画面左上角的小标签，比如「8 倍速」。"""
    safe = text.replace("{", "（").replace("}", "）")
    return (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nYCbCr Matrix: TV.709\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, "
            "PrimaryColour, OutlineColour, BackColour, Bold, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: tag,{font},44,&H00FFFFFF,&H99000000,&H00000000,1,3,14,0,7,108,108,{SAFE_TOP + 60},1\n\n[Events]\n"
            f"Format: Layer, Start, End, Style, Text\nDialogue: 0,0:00:00.00,9:00:00.00,tag,{safe}\n")


# ------------------------------------------------------------------ 画面：一次只算一小段
def crop_of(mode, zoom):
    """这种版面从原画面取哪一块。推近时多留头顶，人脸不往下掉。"""
    x, y, w, h = WINDOW[mode]["crop"]
    return x + (w - w / zoom) / 2, y + (h - h / zoom) * 0.3, w / zoom, h / zoom


def chunks(plan):
    """把片子切成画面构成不变的小段：[(起帧, 止帧)]。每段单独算，不用从头来。"""
    edges = {0, plan["frames"]}
    for entry in plan["inserts"]:
        edges |= {entry["a"], entry["b"]}
    for entry in plan["layout"]:
        edges |= {x for x in (entry["a"], entry["a"] + entry["glide"]) if not any(i["a"] < x < i["b"] for i in plan["inserts"])}
    ordered = sorted(x for x in edges if 0 <= x <= plan["frames"])
    return list(zip(ordered, ordered[1:]))


class Scene:
    """成片里 [a, b) 这几帧的滤镜图。"""

    def __init__(self, plan, work, a, b):
        self.plan, self.work, self.a, self.b, self.fps = plan, work, a, b, plan["fps"]
        self.inputs, self.lines, self.count = [], [], 0

    def read(self, *args):
        self.inputs += args
        self.count += 1
        return self.count - 1

    def name(self):
        return f"t{len(self.lines)}"

    def add(self, text, name=None):
        name = name or self.name()
        self.lines.append(f"{text}[{name}]")
        return name

    def base(self):
        """底片从第 a 帧开始。多减半帧，免得落在两帧中间。"""
        index = self.read("-ss", f"{max(0, self.a - 0.5) / self.fps:.6f}", "-i", self.plan["video"])
        return self.add(f"[{index}:v]setpts=N/({self.fps}*TB),setsar=1")

    def image(self, kind, w, h, r):
        """圆角白块：当遮罩，也当白边。算一次存下来。"""
        path = self.work / f"{kind}_{w}x{h}_{r}.png"
        if not path.is_file():
            inside = f"lte(hypot(max(abs(X-{w - 1}/2)-({w}/2-{r}),0),max(abs(Y-{h - 1}/2)-({h}/2-{r}),0)),{r})"
            run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=white:s={w}x{h},format=rgba", "-vf",
                f"geq=r=255:g=255:b=255:a='255*{inside}'", "-frames:v", "1", "-update", "1", path)
        return self.read("-loop", "1", "-framerate", self.fps, "-i", path.name)

    def tile(self, source, crop, w, h, r, border):
        """真人那一块，带圆角和白边，透明底。"""
        x, y, cw, ch = crop
        picture = self.add(f"[{source}]crop={cw:.3f}:{ch:.3f}:{x:.3f}:{y:.3f},scale={w}:{h}:flags=lanczos,format=rgba")
        mask = self.add(f"[{self.image('mask', w, h, r)}:v]alphaextract")
        picture = self.add(f"[{picture}][{mask}]alphamerge")
        edge = self.image("edge", w + 2 * border, h + 2 * border, r + border)
        return self.add(f"[{edge}:v][{picture}]overlay={border}:{border}:format=rgb:shortest=1")

    def person(self, entry):
        mode, zoom = entry["mode"], entry["zoom"]
        into = self.a - entry["a"]
        if into < entry["glide"]:
            return self.gliding(entry, into)
        base, window = self.base(), WINDOW[mode]
        if mode == "full":
            if zoom == 1:
                return base
            x, y, w, h = crop_of(mode, zoom)
            return self.add(f"[{base}]crop={w:.3f}:{h:.3f}:{x:.3f}:{y:.3f},scale={W}:{H}:flags=lanczos")
        self.lines.append(f"[{base}]split[{base}a][{base}b]")
        back = self.add(f"[{base}a]{BLUR}")
        border = window["border"]
        tile = self.tile(f"{base}b", crop_of(mode, zoom), window["w"], window["h"], window["r"], border)
        tile = self.add(f"[{tile}]{RGB_TO_709}")
        return self.add(f"[{back}][{tile}]overlay={window['x'] - border}:{window['y'] - border}")

    def gliding(self, entry, into):
        """换版面的头几帧：真人从上一个位置缩放到新位置，不是一下跳过去。"""
        before, now = WINDOW[entry["before"]["mode"]], WINDOW[entry["mode"]]
        old, new = crop_of(entry["before"]["mode"], entry["before"]["zoom"]), crop_of(entry["mode"], entry["zoom"])
        sx, sy = before["w"] / old[2], before["h"] / old[3]
        # 新版面要取的那一块，现在正在屏幕上的什么位置
        start = (before["x"] + (new[0] - old[0]) * sx, before["y"] + (new[1] - old[1]) * sy, new[2] * sx, new[3] * sy)
        end = (now["x"], now["y"], now["w"], now["h"])
        shape = now if now["border"] else before
        w, h = (2 * round(max(a, b) / 2) for a, b in zip(start[2:], end[2:]))
        ratio = w / (end[2] if now["border"] else before["w"])
        border, radius = max(1, round(shape["border"] * ratio)), round(shape["r"] * ratio)
        base = self.base()
        self.lines.append(f"[{base}]split[{base}a][{base}b]")
        back = self.add(f"[{base}a]{BLUR},format=yuv444p")
        tile = self.tile(f"{base}b", new, w, h, radius, border)
        p = f"((n+{into + 1})/{entry['glide'] + 1})"
        ease = f"({p}*{p}*(3-2*{p}))"
        grow = lambda i: f"({start[i]:.3f}+({end[i] - start[i]:.3f})*{ease})"
        wide, tall = f"{grow(2)}*{(w + 2 * border) / w:.6f}", f"{grow(3)}*{(h + 2 * border) / h:.6f}"
        # 先转好颜色再缩放：缩放之后再转格式，FFmpeg 会把尺寸定死在第一帧
        tile = self.add(f"[{tile}]scale=out_color_matrix=bt709:out_range=tv,format=yuva444p,scale=w='max(2,{wide})':h='max(2,{tall})':eval=frame:flags=bicubic")
        left, top = f"{grow(0)}-{grow(2)}*{border / w:.6f}", f"{grow(1)}-{grow(3)}*{border / h:.6f}"
        return self.add(f"[{back}][{tile}]overlay=x='{left}':y='{top}':eval=frame:format=yuv444,format=yuv420p")

    def footage(self, media, offset, length):
        """插画面的一段，帧率和颜色都对齐。offset 是已经播过几帧。"""
        if media["still"]:
            index = self.read("-loop", "1", "-framerate", self.fps, "-t", f"{length / self.fps + 0.2:.4f}", "-i", media["file"])
            return f"[{index}:v]format=rgba,setsar=1"
        at = media["start"] + offset / self.fps * media["speed"]
        lead = min(at, 0.5)
        index = self.read("-ss", f"{at - lead:.4f}", "-t", f"{length / self.fps * media['speed'] + lead + 0.3:.4f}", "-i", media["file"])
        return (f"[{index}:{media['stream']['index']}]setpts=(PTS-{lead:.4f}/TB)/{media['speed']},fps={self.fps}:start_time=0,"
                f"scale=trunc(iw*sar/2)*2:ih,setsar=1,{sdr_filter(media['stream'])}"
                f"scale=iw:ih{to_bt709(media['stream'])},tpad=stop_mode=clone:stop_duration={length / self.fps:.4f},trim=end_frame={length},setpts=N/({self.fps}*TB)")

    def insert(self, entry, font):
        length, offset = self.b - self.a, self.a - entry["a"]
        source = self.add(self.footage(entry, offset, length))
        self.lines.append(f"[{source}]split[{source}a][{source}b]")
        back = self.add(f"[{source}a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,gblur=sigma=9,"
                        f"scale={W}:{H}:flags=bicubic,eq=brightness=-0.16,format=yuv420p")
        room = SAFE_BOTTOM - SAFE_TOP
        shape = ""
        if entry["ratio"] > 4 / 3 + 0.01 and entry.get("fit", "full" if entry["still"] else "4:3") == "4:3":
            shape = f"crop=ih*4/3:ih:(iw-ih*4/3)*{number(entry, 'focus', 0.5)}:0,"
        front = self.add(f"[{source}b]{shape}scale={W}:{room}:force_original_aspect_ratio=decrease:force_divisible_by=2")
        place = f"(W-w)/2:{SAFE_TOP}+({room}-h)/2"  # 按安全区居中，竖屏素材也不会压到账号名
        current = self.add(f"[{back}][{front}]overlay={place}")
        if entry.get("pip"):
            small = self.add(self.footage(entry["pip"], offset, length) + ",scale=360:-2,pad=iw+12:ih+12:6:6:white")
            height = round(min(room, W / min(entry["ratio"], 4 / 3) if shape else W / entry["ratio"]))
            bottom = SAFE_TOP + (room + height) // 2
            current = self.add(f"[{current}][{small}]overlay=W-w-150:{min(SAFE_BOTTOM, bottom + 60)}-h")  # 让开右边按钮
        if entry.get("label"):
            name = f"label{self.plan['inserts'].index(entry)}.ass"
            (self.work / name).write_text(label_ass(str(entry["label"]), font), encoding="utf-8-sig", newline="\n")
            current = self.add(f"[{current}]ass={name}")
        return current

    def overlay(self, current, entry):
        first, last = max(entry["a"], self.a), min(entry["b"], self.b)
        delay = (first - self.a) / self.fps
        if entry["still"]:
            index = self.read("-loop", "1", "-framerate", self.fps, "-t", f"{(last - first) / self.fps + 0.2:.4f}", "-i", entry["file"])
        else:  # 动画放完还没到 to：停在最后一帧
            at = min((first - entry["a"]) / self.fps, max(0, entry["length"] - 1 / self.fps))
            index = self.read("-ss", f"{max(0, at - 0.5 / self.fps):.4f}", "-i", entry["file"])
        card = self.add(f"[{index}:v]setpts=PTS-STARTPTS+{delay:.6f}/TB,{RGB_TO_709 if entry['rgb'] else 'format=yuva420p'}")
        return self.add(f"[{current}][{card}]overlay={int(number(entry, 'x', 0))}:{int(number(entry, 'y', 0))}:"
                        f"enable='between(n,{first - self.a},{last - self.a - 1})':eof_action=repeat")

    def build(self, font):
        plan, length = self.plan, self.b - self.a
        insert = next((entry for entry in plan["inserts"] if entry["a"] <= self.a < entry["b"]), None)
        current = self.insert(insert, font) if insert else self.person(next(e for e in plan["layout"] if e["a"] <= self.a < e["b"]))
        for entry in plan["overlays"]:
            if entry["a"] < self.b and entry["b"] > self.a:
                current = self.overlay(current, entry)
        if plan["srt"]:
            shift = self.a / self.fps
            current = self.add(f"[{current}]setpts=PTS+{shift:.6f}/TB,ass=subtitle.ass,setpts=PTS-{shift:.6f}/TB")
        self.lines.append(f"[{current}]format=yuv420p,tpad=stop_mode=clone:stop={length},trim=end_frame={length},setpts=N/({self.fps}*TB)[v]")
        graph = self.work / "graph.txt"
        graph.write_text(";\n".join(self.lines), encoding="utf-8")
        return self.inputs, graph.name


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--output", type=Path, help="整片 MP4")
    parser.add_argument("--frame", help="只出这几秒的单帧，逗号隔开")
    parser.add_argument("--out", type=Path, help="单帧放哪个文件夹")
    parser.add_argument("--font", help="字幕字体名，默认按系统选")
    parser.add_argument("--max-chars", type=int, default=17, help="字幕一行最多几个字，默认 17")
    parser.add_argument("--preset", default="medium")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if bool(args.output) == bool(args.frame) or (args.frame and not args.out):
        raise ToolError("二选一：--output 出整片；--frame 配 --out 看单帧")
    plan = load(args.plan.resolve(strict=True))
    font = subtitle_font(args.font)
    with TemporaryDirectory(prefix="allin-compose-") as folder:
        work = Path(folder)
        if plan["srt"]:
            write_ass(plan, work / "subtitle.ass", font, args.max_chars)
        if args.frame:
            args.out.mkdir(parents=True, exist_ok=True)
            files = []
            for t in (float(x) for x in args.frame.split(",")):
                if not 0 <= t < plan["duration"]:
                    raise ToolError(f"{t} 秒不在片子里（{plan['duration']:.2f} 秒）")
                n = min(plan["frames"] - 1, round(t * plan["fps"]))
                target = (args.out / f"单帧_{t:g}s.png").resolve()
                inputs, graph = Scene(plan, work, n, n + 1).build(font)
                run("ffmpeg", "-y", "-v", "error", *inputs, graph_option(), graph, "-map", "[v]", "-frames:v", "1", "-update", "1", target, cwd=work)
                files.append(str(target))
            print(json.dumps({"frames": files, "warnings": plan["warnings"]}, ensure_ascii=False))
            return
        output = new_file(args.output, args.force, [plan["video"], *(e["file"] for e in plan["inserts"] + plan["overlays"])])
        if plan["srt"] and plan["srt"] != output.with_suffix(".srt"):
            new_file(output.with_suffix(".srt"), args.force)
        with TemporaryDirectory(dir=output.parent, prefix=".compose-") as beside:
            picture, movie = Path(beside) / "picture.mp4", Path(beside) / "movie.mp4"
            with FrameSink(picture, W, H, plan["fps"], args.preset, 18) as sink:
                for a, b in chunks(plan):
                    inputs, graph = Scene(plan, work, a, b).build(font)
                    sink.add(b - a, inputs, graph, cwd=work)
            actual = count_frames(picture)
            if actual != plan["frames"]:
                raise ToolError(f"合成后帧数不对：应该 {plan['frames']}，实际 {actual}")
            run("ffmpeg", "-y", "-v", "error", "-i", picture, "-i", plan["video"], "-map", "0:v", "-map", "1:a?", "-c", "copy",
                "-movflags", "+faststart", movie)
            movie.replace(output)
        if plan["srt"]:
            output.with_suffix(".srt").write_text(plan["srt"].read_text(encoding="utf-8-sig"), encoding="utf-8", newline="\n")
    print(json.dumps({"video": str(output), "duration_seconds": round(plan["duration"], 3), "subtitle_font": font,
                      "warnings": plan["warnings"]}, ensure_ascii=False))


if __name__ == "__main__":
    main_guard(main)
