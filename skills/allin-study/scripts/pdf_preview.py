#!/usr/bin/env python3
"""把 PDF 逐页转成 PNG，再拼一张总览，用来检查分页、断图和空白页。

用法：
    python pdf_preview.py 笔记.pdf --out 预览目录 [--pages 1,3-5] [--scale 1.3]

需要 Python 3.11+，第三方库 pypdfium2 和 Pillow。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]


def parse_pages(text: str | None, total: int) -> list[int]:
    if not text:
        return list(range(total))
    picked: set[int] = set()
    for part in text.replace("，", ",").split(","):
        lo, _, hi = part.strip().partition("-")
        picked.update(range(int(lo), int(hi or lo) + 1))
    return [p - 1 for p in sorted(picked) if 1 <= p <= total]


def main() -> int:
    ap = argparse.ArgumentParser(description="PDF 逐页转 PNG 并拼总览")
    ap.add_argument("pdf", type=Path, help="要检查的 PDF")
    ap.add_argument("--out", type=Path, help="输出目录，默认在 PDF 旁边建「<文件名>_预览」")
    ap.add_argument("--pages", help="只看某几页，例如 1,3-5")
    ap.add_argument("--scale", type=float, default=1.3, help="清晰度，默认 1.3")
    args = ap.parse_args()

    try:
        import pypdfium2 as pdfium
        from PIL import Image
    except ImportError as err:
        print(f"缺少 Python 库 {err.name}。安装：python -m pip install pypdfium2 pillow", file=sys.stderr)
        return 1
    if not args.pdf.is_file():
        print(f"找不到 PDF：{args.pdf}", file=sys.stderr)
        return 1
    out = (args.out or args.pdf.with_name(f"{args.pdf.stem}_预览")).resolve()
    if out.is_relative_to(SKILL_DIR):
        print("产物不写进 skill 目录，用 --out 指定你自己的项目目录。", file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)

    doc = pdfium.PdfDocument(str(args.pdf))
    thumbs = []
    for i in parse_pages(args.pages, len(doc)):
        img = doc[i].render(scale=args.scale).to_pil().convert("RGB")
        img.save(out / f"p{i + 1:03d}.png")
        thumbs.append(img.resize((420, round(420 * img.height / img.width))))
    if thumbs:
        cols, gap = 4, 12
        h = max(t.height for t in thumbs)
        rows = -(-len(thumbs) // cols)
        sheet = Image.new("RGB", (gap + cols * (420 + gap), gap + rows * (h + gap)), "#6b7280")
        for k, t in enumerate(thumbs):
            sheet.paste(t, (gap + k % cols * (420 + gap), gap + k // cols * (h + gap)))
        sheet.save(out / "总览.png")
    print(f"共 {len(doc)} 页，转了 {len(thumbs)} 页：{out}")
    return 0


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        sys.exit("需要 Python 3.11 或更新的版本，现在是 " + sys.version.split()[0])
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
