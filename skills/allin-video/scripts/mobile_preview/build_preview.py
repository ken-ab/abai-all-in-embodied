"""生成三平台手机构图预览：同一条 MP4 在抖音、视频号、小红书界面里分别长什么样，旁边可以点选封面。

  python build_preview.py --video 成片.mp4 --title "本期标题" --covers 封面/ --srt 字幕.srt --out 手机预览 --start

界面是画出来的参考，不是平台截图。"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from serve_preview import REGISTRY, atomic_json
from _common import ToolError, main_guard, run, tool

HERE = Path(__file__).resolve().parent

def media_link(source, destination):
    if destination.exists() and os.path.samefile(source, destination):
        return "hardlink"
    tmp = destination.with_name(destination.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        try:
            os.link(source, tmp)
            method = "hardlink"
        except OSError:
            shutil.copy2(source, tmp)
            method = "copy"
        os.replace(tmp, destination)
        return method
    finally:
        if tmp.exists():
            tmp.unlink()

def read_long_subtitle(path):
    cues = []
    pattern = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)\s*\n(.+?)(?=\n\s*\n|\Z)", re.S)
    for match in pattern.finditer(Path(path).read_text(encoding="utf-8-sig")):
        g = match.groups()
        t = int(g[0])*3600 + int(g[1])*60 + int(g[2]) + int(g[3])/1000
        end = int(g[4])*3600 + int(g[5])*60 + int(g[6]) + int(g[7])/1000
        weighted = sum(1 if ord(c)>127 else .5 for c in g[8] if not c.isspace())
        cues.append((weighted, (t+end)/2))
    return max(cues)[1] if cues else None

def cover_list(source, out):
    """把候选封面放进预览目录，页面上可以点着换。source 是文件夹或逗号隔开的文件。"""
    if not source:
        return []
    if Path(source).is_dir():
        files = sorted(p for p in Path(source).iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} and "总览" not in p.name)
    elif not Path(source).exists() and "," not in source:
        files = []
    else:
        files = [Path(p).resolve(strict=True) for p in source.split(",")]
    if not files:
        print(f"{source} 里还没有封面，先不带候选封面。做好以后再跑一次就有了", file=sys.stderr)
        return []
    if len(files) > 20:
        raise ToolError(f"封面有 {len(files)} 张，最多放 20 张")
    for old in out.glob("cover_[0-9][0-9].*"):
        old.unlink()
    covers = []
    for number, file in enumerate(files, 1):
        suffix = ".jpg" if file.suffix.lower() == ".jpeg" else file.suffix.lower()
        name = f"cover_{number:02d}{suffix}"
        media_link(file, out / name)
        covers.append({"file": name, "label": file.stem})
    return covers

def build(args):
    video = Path(args.video).resolve(strict=True)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    ident = hashlib.sha256(str(out).lower().encode()).hexdigest()[:16]
    probe = json.loads(subprocess.check_output([tool("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)], encoding="utf-8"))
    vs = next(s for s in probe["streams"] if s["codec_type"] == "video")
    duration = float(probe["format"]["duration"])
    initial = min(max(0, args.initial_time), max(0, duration-.1))
    checks = [{"label":"开头", "time":min(2,duration/2)}, {"label":"中段", "time":duration/2}, {"label":"结尾", "time":max(0,duration-5)}]
    if args.srt:
        longest = read_long_subtitle(args.srt)
        if longest is not None:
            checks.insert(1, {"label":"长字幕", "time":longest})
    if args.checkpoints:
        checks = json.loads(Path(args.checkpoints).read_text(encoding="utf-8-sig"))
    for item in checks:
        if not isinstance(item.get("label"), str) or not 0 <= float(item["time"]) < duration:
            raise ValueError("检查点必须包含label和成片时长内的time")
    # A previous MP4 may still be open in the browser on Windows. Give each
    # verified version its own immutable URL instead of replacing an open file.
    with video.open("rb") as source:
        digest = hashlib.file_digest(source,"sha256").hexdigest()
    video_name = "video_" + digest[:12] + ".mp4"
    storage = media_link(video, out / video_name)
    cover_name = None
    if args.cover:
        cover = Path(args.cover).resolve(strict=True)
        suffix = cover.suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("封面请用PNG、JPEG或WebP")
        cover_name = "cover" + (".jpg" if suffix == ".jpeg" else suffix)
        media_link(cover, out / cover_name)
    covers = cover_list(args.covers, out)
    if covers and cover_name is None:
        cover_name = covers[0]["file"]
    run("ffmpeg", "-y", "-v", "error", "-ss", initial, "-i", video, "-frames:v", "1", "-q:v", "2", out / "poster.jpg")
    built = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    config = {"id":ident,"title":args.title,"description":args.description,
              "author":args.author,"series":args.series,"covers":covers,
              "video":video_name,"cover":cover_name,"poster":"poster.jpg",
              "duration":duration,"width":vs["width"],"height":vs["height"],
              "initial_time":initial,"checkpoints":checks,"built_at":built}
    template = (HERE / "index.template.html").read_text(encoding="utf-8")
    html = template.replace("/*__CSS__*/", (HERE / "app.css").read_text(encoding="utf-8"))
    html = html.replace("/*__CONFIG__*/", json.dumps(config, ensure_ascii=False).replace("<", "\\u003c"))
    html = html.replace("/*__JS__*/", (HERE / "app.js").read_text(encoding="utf-8"))
    (out / "index.html").write_text(html, encoding="utf-8")
    manifest = {"generated_at":built,"id":ident,"source_video":str(video),"source_bytes":video.stat().st_size,
                "source_sha256":digest,
                "media_storage":storage,"source_cover":str(Path(args.cover).resolve()) if args.cover else None,
                "page":str(out/"index.html"),"config":config,"scope":"本地模拟，非平台真实发布截图"}
    atomic_json(out / "预览清单.json", manifest)
    registry = json.loads(REGISTRY.read_text(encoding="utf-8")) if REGISTRY.exists() else {}
    registry[ident] = {"directory":str(out),"title":args.title,"built_at":built}
    atomic_json(REGISTRY, registry)
    if os.name == "nt":
        quote = lambda s: "'" + str(s).replace("'", "''") + "'"
        ps = "& " + quote(sys.executable) + " -X utf8 " + quote(HERE/"launch_preview.py") + " --id " + quote(ident) + " --open\n"
        (out / "启动手机预览.ps1").write_text(ps, encoding="utf-8-sig")
        (out / "打开手机预览.cmd").write_text('@echo off\r\nchcp 65001 >nul\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0启动手机预览.ps1"\r\n', encoding="utf-8")
        launcher = out / "打开手机预览.cmd"
    else:
        launcher = out / "打开手机预览.command"
        command = [sys.executable, "-X", "utf8", str(HERE / "launch_preview.py"), "--id", ident, "--open"]
        launcher.write_text("#!/bin/sh\nexec " + shlex.join(command) + "\n", encoding="utf-8")
        launcher.chmod(0o755)
    url = None
    if args.start:
        from launch_preview import ensure_service
        url = ensure_service() + "/p/" + ident + "/"
        manifest["url"] = url
        atomic_json(out / "预览清单.json", manifest)
    result = {"page":str(out/"index.html"),"launcher":str(launcher),"url":url,"id":ident}
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--video", required=True)
    p.add_argument("--title", required=True, help="发布标题")
    p.add_argument("--description", default="", help="正文首行和话题")
    p.add_argument("--author", default="创作者", help="显示的账号名")
    p.add_argument("--series", default="", help="系列名，显示在页面左上角")
    p.add_argument("--cover", help="已经选定的主封面")
    p.add_argument("--covers", help="候选封面文件夹，或逗号隔开的多个文件")
    p.add_argument("--out", required=True, help="预览文件夹，放在本期目录里")
    p.add_argument("--srt", help="字幕，自动加一个长字幕检查点")
    p.add_argument("--checkpoints", help="检查点 JSON：[{\"label\": \"图卡\", \"time\": 12.3}]")
    p.add_argument("--initial-time", type=float, default=2)
    p.add_argument("--start", action="store_true", help="顺便启动本地服务，返回网址")
    build(p.parse_args())

if __name__ == "__main__":
    main_guard(main)
