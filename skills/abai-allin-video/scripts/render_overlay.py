"""把 HTML 图卡渲染成透明底的 PNG 或 MOV，给剪辑器或 compose.py 叠到口播上。

  python render_overlay.py 卡片/步骤.html --still 2.5 --output 卡片/步骤.png
  python render_overlay.py 卡片/步骤.html --duration 4 --output 卡片/步骤.mov
  python render_overlay.py 卡片/*.html --sheet 卡片/总览.png

图卡怎么写：
  · 网页底色透明，画布默认 1080×1920，卡片自己排好位置；
  · 有动画时定义 window.setT = t => { ... }，按成片里的相对秒数把画面摆到那一刻。
    不要用 CSS 动画和定时器，逐帧截图抓不准；
  · 可选 window.CARD = {duration: 4, still: 2.5}，不写参数时就用它；
  · 盖满整屏的卡（截图缓推这类），给要看清的部分加 data-safe，安全区只查它们。

需要 Playwright：python -m pip install playwright。电脑上有 Edge 或 Chrome 就直接用，都没有再跑 python -m playwright install chromium。
"""
from __future__ import annotations

from _common import ToolError, main_guard, new_file, run

import argparse
import glob
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

try:
    from playwright.sync_api import Error as BrowserError, sync_playwright
except ImportError:
    sync_playwright, BrowserError = None, Exception


def open_browser(playwright):
    for options in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
        try:
            return playwright.chromium.launch(**options)
        except BrowserError:
            continue
    raise ToolError("没找到能用的浏览器。装 Edge 或 Chrome，或者运行 python -m playwright install chromium")


def open_card(browser, file, width, height, scale):
    page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=scale)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(file.as_uri())
    page.evaluate("document.fonts.ready.then(() => true)")
    page.evaluate("Promise.all([...document.images].map(i => i.complete ? 0 : new Promise(r => {i.onload = i.onerror = r})))")
    broken = page.evaluate("[...document.images].filter(i => !i.naturalWidth).map(i => i.getAttribute('src'))")
    if broken:
        raise ToolError(f"{file.name} 里有图片没加载出来：{', '.join(map(str, broken))}")
    if errors:
        raise ToolError(f"{file.name} 里的脚本报错：{errors[0]}")
    return page


def settings(page):
    card = page.evaluate("window.CARD || {}")
    return card, page.evaluate("typeof window.setT === 'function'")


def shoot(page, t, animated):
    if animated:
        page.evaluate("async t => { await window.setT(t); await new Promise(requestAnimationFrame); }", t)
    return page.screenshot(omit_background=True, animations="disabled", caret="hide")


def box(page, t, animated, duration):
    """卡片真正占用的范围。算给安全区检查用。动画每 0.1 秒看一次，取最大的范围；开头 0.25 秒弹入会冲过头，不算。"""
    if not animated:
        return box_now(page)
    moments = [t, *(0.25 + 0.1 * i for i in range(int(max(0, duration - 0.25) * 10) + 1))]
    boxes = []
    for moment in moments:
        page.evaluate("t => window.setT(t)", moment)
        boxes.append(box_now(page))
    boxes = [b for b in boxes if b]
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)] if boxes else None


def box_now(page):
    return page.evaluate("""() => {
      let a = Infinity, b = Infinity, c = -Infinity, d = -Infinity;
      const marked = [...document.querySelectorAll('[data-safe]')];  // 整屏的卡只量要看清的部分
      for (const e of marked.length ? marked.flatMap(m => [m, ...m.querySelectorAll('*')]) : document.body.querySelectorAll('*')) {
        const s = getComputedStyle(e), q = e.getBoundingClientRect();
        const r = { left: q.left, top: q.top, right: q.right, bottom: q.bottom };
        const painted = s.backgroundImage !== 'none' || !/rgba\\(0, 0, 0, 0\\)|transparent/.test(s.backgroundColor)
          || parseFloat(s.borderTopWidth) > 0 || ['IMG', 'SVG', 'CANVAS'].includes(e.tagName.toUpperCase());
        const words = [...e.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim());
        if (!painted) {
          if (!words.length) continue;
          const spans = words.map(n => { const range = document.createRange(); range.selectNodeContents(n); return range.getBoundingClientRect(); });  // 只有字的，量字占的地方，不量整行
          r.left = Math.min(...spans.map(b => b.left)); r.top = Math.min(...spans.map(b => b.top));
          r.right = Math.max(...spans.map(b => b.right)); r.bottom = Math.max(...spans.map(b => b.bottom));
        }
        for (let up = e.parentElement; up && up !== document.body; up = up.parentElement) {
          if (getComputedStyle(up).overflow === 'visible') continue;  // 外层裁掉的部分看不见，不算
          const m = up.getBoundingClientRect();
          r.left = Math.max(r.left, m.left); r.top = Math.max(r.top, m.top); r.right = Math.min(r.right, m.right); r.bottom = Math.min(r.bottom, m.bottom);
        }
        if (r.right <= r.left || r.bottom <= r.top || s.visibility === 'hidden' || +s.opacity === 0) continue;
        a = Math.min(a, r.left); b = Math.min(b, r.top); c = Math.max(c, r.right); d = Math.max(d, r.bottom);
      }
      return a === Infinity ? null : [a, b, c, d].map(Math.round);
    }""")


def warn_safe(name, area, args):
    if area is None:
        raise ToolError(f"{name} 是空的，没有任何可见内容")
    left, top, right, bottom = area
    notes = []
    if top < args.safe_top:
        notes.append(f"顶边 y={top}，高于 {args.safe_top}，会被平台顶栏挡住")
    if bottom > args.safe_bottom:
        notes.append(f"底边 y={bottom}，低于 {args.safe_bottom}，会压到账号名和文案")
    if left < 0 or right > args.width:
        notes.append(f"左右超出画面：x={left} 到 {right}")
    elif args.safe_top and args.width == 1080 and (left < 90 or right > 990):
        notes.append(f"左右到 x={left} 和 {right}，离边太近：全面屏铺满时两边各裁掉约 9%，收到 97–983 之间")
    elif args.safe_top and args.width == 1080 and right > 930 and bottom > 1100:
        notes.append(f"右边到 x={right}、底边到 y={bottom}，会碰到点赞、评论那一列。收窄到 720 左右、往左挪一点；整屏的画面不用管")
    return notes


def render_movie(page, args, animated, duration, output):
    frames = max(1, round(duration * args.fps))
    with TemporaryDirectory(dir=output.parent, prefix=".overlay-") as folder:
        for index in range(frames):
            (Path(folder) / f"{index:05d}.png").write_bytes(shoot(page, index / args.fps, animated))
        movie = Path(folder) / "out.mov"
        codec = ["-c:v", "qtrle"] if args.codec == "qtrle" else \
            ["-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuva444p10le,setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709",
             "-c:v", "prores_ks", "-profile:v", "4444", "-vendor", "apl0"]
        run("ffmpeg", "-v", "error", "-framerate", args.fps, "-i", Path(folder) / "%05d.png", *codec, movie)
        movie.replace(output)
    return frames


def sheet(pages, output, width, height):
    """所有图卡各截一张，垫上深灰底拼成总览，先自查再开剪。"""
    with TemporaryDirectory(prefix="allin-sheet-") as folder:
        folder = Path(folder)
        for index, image in enumerate(pages):  # 先各自垫底缩小成一样的格式：整屏不透明的卡截出来没有透明通道，混着拼会丢掉前面的
            (folder / "card.png").write_bytes(image)
            run("ffmpeg", "-y", "-v", "error", "-i", folder / "card.png", "-filter_complex",
                f"color=0x4b5058:s={width}x{height}[b];[b][0:v]overlay,scale=320:-2,format=rgb24", "-frames:v", "1", "-update", "1", folder / f"{index:03d}.png")
        columns = min(5, len(pages))
        rows = math.ceil(len(pages) / columns)
        run("ffmpeg", "-y", "-v", "error", "-framerate", "1", "-i", folder / "%03d.png",
            "-vf", f"tile={columns}x{rows}:padding=10:margin=10:color=white", "-frames:v", "1", "-update", "1", output)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cards", nargs="+", help="图卡 HTML，可以写多个")
    parser.add_argument("--output", type=Path, help=".png 出一张静止图，.mov 出透明动画；只能配一张图卡")
    parser.add_argument("--still", type=float, help="静止图取第几秒")
    parser.add_argument("--duration", type=float, help="动画多少秒")
    parser.add_argument("--sheet", type=Path, help="所有图卡拼一张总览 PNG")
    parser.add_argument("--fps", type=int, choices=(24, 25, 30, 50, 60), default=30)
    parser.add_argument("--width", type=int, default=1080)
    parser.add_argument("--height", type=int, default=1920)
    parser.add_argument("--scale", type=float, default=1, help="输出放大倍数")
    parser.add_argument("--codec", choices=("prores", "qtrle"), default="prores",
                        help="prores 各剪辑器都认；qtrle 无损但文件大。默认 prores")
    parser.add_argument("--safe-top", type=int, default=200, help="顶边不高于这个 y，默认 200；横版写 0")
    parser.add_argument("--safe-bottom", type=int, default=1670, help="底边不低于这个 y，默认 1670")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if sync_playwright is None:
        raise ToolError("没装 Playwright。运行 python -m pip install playwright；电脑上有 Edge 或 Chrome 就不用再装浏览器")
    files = [Path(p).resolve(strict=True) for pattern in args.cards
             for p in (sorted(glob.glob(pattern)) or [pattern])]
    if not args.output and not args.sheet:
        raise ToolError("--output 和 --sheet 至少写一个")
    if args.output and len(files) != 1:
        raise ToolError("--output 一次只能出一张图卡；多张请用 --sheet，或分开跑")
    if args.output and args.output.suffix.lower() not in (".png", ".mov"):
        raise ToolError("--output 要以 .png 或 .mov 结尾")
    result, images = [], []
    with sync_playwright() as playwright:
        browser = open_browser(playwright)
        try:
            for file in files:
                page = open_card(browser, file, args.width, args.height, args.scale)
                card, animated = settings(page)
                duration = args.duration or card.get("duration") or 3.0
                still = args.still if args.still is not None else card.get("still", duration if animated else 0)
                row = {"card": file.name, "animated": animated, "box": box(page, still, animated, duration)}
                row["warnings"] = warn_safe(file.name, row["box"], args)
                if args.output:
                    output = new_file(args.output, args.force)
                    if output.suffix.lower() == ".png":
                        output.write_bytes(shoot(page, still, animated))
                    else:
                        if not animated:
                            row["warnings"].append("这张卡没有 setT，动画里每一帧都一样，出 PNG 就够了")
                        row["frames"] = render_movie(page, args, animated, duration, output)
                        row["duration"] = row["frames"] / args.fps
                    row["output"] = str(output)
                if args.sheet:
                    images.append(shoot(page, still, animated))
                result.append(row)
                page.close()
        finally:
            browser.close()
    if args.sheet:
        target = new_file(args.sheet, args.force)
        sheet(images, target, round(args.width * args.scale), round(args.height * args.scale))
        result.append({"sheet": str(target)})
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main_guard(main)
