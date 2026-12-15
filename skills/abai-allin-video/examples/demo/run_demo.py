"""不用任何素材，把整条流水线跑一遍，确认这台电脑能用，也看看每一步出来什么。

  python examples/demo/run_demo.py --out 某个空文件夹

人物是画的，声音是合成的嗡嗡声，故事按作者第 46 期改编，里面的天数不是真实记录。需要 FFmpeg 和 Playwright。
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent.parent
sys.path.insert(0, str(SKILL / "scripts"))
from _common import ToolError, main_guard, run  # noqa: E402

import argparse
import json
import shutil
import subprocess

# 原片时间：起、止、口播
LINES = [(0.4, 3.0, "平着夹螺栓 训了两天 全白干了"), (3.6, 6.2, "真机一上 老是插不进去"),
         (6.8, 8.7, "后来才发现 平着夹的时候"), (8.7, 11.2, "手腕上的相机看不见孔"),
         (11.8, 14.6, "改成竖着夹 孔就看得见了"), (15.2, 17.4, "重新录 重新训 明天见分晓")]
# 保留清单：起、止、倍速。中间那两句是连着说的，算一段
KEEP = [(0.3, 3.1, 1.1), (3.5, 6.3, 1), (6.7, 11.3, 1), (11.7, 14.7, 1), (15.1, 17.5, 1)]


def step(title, script, *args):
    print(f"\n== {title}", flush=True)
    done = subprocess.run([sys.executable, "-X", "utf8", str(SKILL / "scripts" / script), *map(str, args)])
    if done.returncode:
        raise ToolError(f"这一步没过：{title}")


def stamp(t):
    return f"00:00:{int(t):02d},{round(t % 1 * 1000):03d}"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--no-server", action="store_true", help="不启动手机预览的本地服务")
    args = parser.parse_args()
    out = args.out.resolve()
    if out.exists() and any(out.iterdir()):
        raise ToolError(f"{out} 不是空的，换一个")
    (out / "tmp").mkdir(parents=True, exist_ok=True)
    (out / "素材").mkdir()

    step("画一段假口播当原片", "render_overlay.py", HERE / "人物.html", "--duration", 18, "--codec", "qtrle",
         "--safe-top", 0, "--safe-bottom", 1920, "--output", out / "tmp" / "人物.mov")
    talking = "+".join(f"between(t,{a},{b})" for a, b, _ in LINES)  # 有台词的时候才出声
    run("ffmpeg", "-v", "error", "-i", out / "tmp" / "人物.mov", "-f", "lavfi", "-i",
        f"aevalsrc='0.16*(sin(2*PI*130*t)+0.5*sin(2*PI*260*t)+0.3*sin(2*PI*390*t))*max(0,sin(2*PI*2.6*t))*min(1,{talking})"
        "+0.004*(random(0)-0.5)':s=48000:d=18", "-shortest", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-c:a", "aac", out / "素材" / "主讲.mp4")

    write(out / "转写" / "主讲.srt", "\n\n".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{text}" for i, (a, b, text) in enumerate(LINES, 1)) + "\n")
    write(out / "keep.json", json.dumps({"sources": {"talk": {"video": "素材/主讲.mp4", "srt": "转写/主讲.srt"}},
                                         "keep": [{"source": "talk", "start": a, "end": b, **({"speed": s} if s != 1 else {})}
                                                  for a, b, s in KEEP]}, ensure_ascii=False, indent=2) + "\n")
    step("按保留清单粗剪，字幕跟着重排", "rough_cut.py", "render", "--plan", out / "keep.json", "--output", out / "tmp" / "粗剪.mp4",
         "--timeline", out / "tmp" / "时间线.json", "--preset", "veryfast")

    for name in ("card.css", "card.js", "对比卡.html", "大字贴纸.html"):
        (out / "卡片").mkdir(exist_ok=True)
        shutil.copy2(SKILL / "examples" / "cards" / name, out / "卡片" / name)
    at = [row["start"] for row in json.loads((out / "tmp" / "时间线.json").read_text(encoding="utf-8"))]
    card = (out / "卡片" / "对比卡.html").read_text(encoding="utf-8")  # 说到「竖着夹」，右边那半才出
    write(out / "卡片" / "对比卡.html", card.replace("RIGHT_AT = 2.0", f"RIGHT_AT = {at[3] - at[2]:.2f}").replace("duration: 4, still: 3.6", f"duration: {at[4] - at[2] - 0.1:.2f}, still: {at[4] - at[2] - 0.5:.2f}"))
    step("图卡先出总览", "render_overlay.py", out / "卡片" / "*.html", "--sheet", out / "卡片" / "总览.png")
    step("渲染对比卡动画", "render_overlay.py", out / "卡片" / "对比卡.html", "--output", out / "卡片" / "对比卡.mov")
    step("渲染大字贴纸", "render_overlay.py", out / "卡片" / "大字贴纸.html", "--output", out / "卡片" / "大字贴纸.mov")

    write(out / "合成.json", json.dumps({
        "video": "tmp/粗剪.mp4", "srt": "tmp/粗剪.srt",
        "layout": [{"from": 0, "mode": "frame"}, {"from": at[1], "mode": "full", "zoom": 1.1}, {"from": at[2], "mode": "card"},
                   {"from": at[4], "mode": "full", "zoom": 1.08}],
        "overlays": [{"file": "卡片/大字贴纸.mov", "from": 0.3, "to": at[1]}, {"file": "卡片/对比卡.mov", "from": at[2] + 0.1, "to": at[4]}]},
        ensure_ascii=False, indent=2) + "\n")
    step("先看两个单帧", "compose.py", out / "合成.json", "--frame", f"1.2,{at[3] - 0.5:.2f}", "--out", out / "tmp" / "试看")
    step("合成", "compose.py", out / "合成.json", "--output", out / "tmp" / "合成.mp4", "--preset", "veryfast")
    step("降噪、统一响度", "finish_audio.py", "apply", out / "tmp" / "合成.mp4", "--output", out / "output" / "成片.mp4")
    step("技术检查和抽帧总览", "check_video.py", out / "output" / "成片.mp4", "--srt", out / "output" / "成片.srt", "--out", out / "验收", "--every", 1)
    step("三平台手机预览", "mobile_preview/build_preview.py", "--video", out / "output" / "成片.mp4", "--title", "平着夹训了两天，全白干了",
         "--description", "学具身的第 N 天。#具身智能 #科研日常", "--author", "示例账号", "--series", "示例系列",
         "--srt", out / "output" / "成片.srt", "--out", out / "手机预览", *([] if args.no_server else ["--start"]))
    print(f"\n都跑通了。成片：{out / 'output' / '成片.mp4'}\n抽帧总览：{out / '验收'}\n手机预览：打开 {out / '手机预览' / 'index.html'}")


if __name__ == "__main__":
    main_guard(main)
