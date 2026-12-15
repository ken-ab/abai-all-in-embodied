"""复盘回执：把各平台后台看到的数字填进固定格式，校验口径，和自己的往期比。

  python receipt.py new --episode Day43 --platform douyin --hours 24 \\
         --published 2026-01-05T18:00:00+08:00 --out 复盘/回执
  python receipt.py check 复盘/回执/*.json
  python receipt.py report 复盘/回执/Day43-douyin-72h.json --history 复盘/回执 --out 复盘/Day43-抖音-72h.md
  python receipt.py due 复盘/发布记录.json --receipts 复盘/回执

数字由你自己从后台抄，或者让有权限的助手读你自己的后台。脚本不登录、不联网、不抓取。
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    sys.exit("需要 Python 3.11 或更新版本")

import argparse
import glob
import json
import math
import re
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLATFORMS = {"douyin": "抖音", "xiaohongshu": "小红书", "wechat_channels": "视频号", "bilibili": "B 站"}
METRICS = {"impressions": ("曝光", ""), "plays": ("播放", ""), "views": ("观看", ""), "likes": ("点赞", ""),
           "comments": ("评论", ""), "shares": ("分享", ""), "saves": ("收藏", ""), "danmaku": ("弹幕", ""),
           "coins": ("投币", ""), "followers_gained": ("涨粉", ""), "followers_lost": ("掉粉", ""),
           "avg_watch_sec": ("平均观看", " 秒"), "avg_watch_pct": ("平均观看进度", "%"),
           "bounce_2s_pct": ("2 秒跳出", "%"), "finish_5s_pct": ("5 秒完播", "%"), "completion_pct": ("完播", "%"),
           "cover_ctr_pct": ("封面点击率", "%"), "follower_plays_pct": ("粉丝播放占比", "%")}
WINDOWS = (24, 72)


class Invalid(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Invalid(message)


def moment(value, field):
    require(isinstance(value, str), f"{field} 要写时间")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise Invalid(f"{field} 的时间格式不对，写成 2026-01-05T18:00:00+08:00") from exc
    require(parsed.tzinfo is not None, f"{field} 要带时区，例如 +08:00")
    return parsed


def validate(item):
    require(item.get("schema_version") == 1, "schema_version 要写 1")
    require(isinstance(item.get("episode"), str) and item["episode"].strip(), "要写 episode，例如 Day43")
    require(item.get("platform") in PLATFORMS, "platform 只能是 " + "、".join(PLATFORMS))
    require(item.get("window_hours") in WINDOWS, "window_hours 只能是 24 或 72")
    published, captured = moment(item.get("published_at"), "published_at"), moment(item.get("captured_at"), "captured_at")
    require(captured >= published, "采集时间早于发表时间")
    cutoff = item.get("statistics_as_of")
    if cutoff is not None:
        require(moment(cutoff, "statistics_as_of") <= captured, "统计截止晚于采集时间")
    metrics = item.get("metrics")
    require(isinstance(metrics, dict) and metrics, "要有 metrics")
    for name, value in metrics.items():
        require(name in METRICS, f"不认识的指标：{name}")
        if value is None:
            continue
        require(type(value) in (int, float) and math.isfinite(value) and value >= 0, f"{name} 要写非负数字，没有就写 null")
        if name.endswith("_pct"):
            require(value <= 100, f"{name} 写百分点，例如 35.2，不能超过 100")
    require(any(v is not None for v in metrics.values()), "所有指标都是空的，这份回执没有内容")
    for note in item.get("drop_points", []):
        require(re.fullmatch(r"\d{1,2}:\d{2}", str(note.get("at", ""))), "drop_points 的 at 写成 01:40")
        require(isinstance(note.get("what"), str), "drop_points 要写 what，那一段讲了什么、用了什么画面")
    comments = item.get("top_comments", [])
    require(isinstance(comments, list) and all(isinstance(c, str) for c in comments), "top_comments 是一组文字，不要写评论者的昵称")
    return item


def read(path):
    try:
        return validate(json.loads(Path(path).read_text(encoding="utf-8-sig")))
    except (Invalid, json.JSONDecodeError) as exc:
        raise Invalid(f"{path}：{exc}") from exc


def filled(folder):
    """文件夹里填好的回执。没填完或格式不对的提一句，跳过，不影响别的。"""
    for file in sorted(Path(folder).glob("*.json")):
        try:
            yield file, read(file)
        except Invalid as exc:
            print(f"跳过还没填好的回执：{exc}", file=sys.stderr)


def ratio(metrics, top):
    base = metrics.get("plays") or metrics.get("views")
    return round(metrics[top] / base * 100, 2) if base and metrics.get(top) is not None else None


def history(folder, item, path):
    """同平台、同窗口、在这条之前发表的往期。别的平台和别的窗口不能混进来比。"""
    rows = []
    for file, other in filled(folder):
        if file.resolve() == Path(path).resolve():
            continue
        if (other["platform"], other["window_hours"]) == (item["platform"], item["window_hours"]) and \
                moment(other["published_at"], "") < moment(item["published_at"], ""):
            rows.append(other)
    return rows


def show(value, unit=""):
    return "没有" if value is None else f"{value:,}{unit}"


def report(path, folder=None):
    item = read(path)
    metrics = item["metrics"]
    published, captured = moment(item["published_at"], ""), moment(item["captured_at"], "")
    late = captured - published - timedelta(hours=item["window_hours"])
    past = history(folder, item, path) if folder else []
    lines = [f"# {item['episode']} · {PLATFORMS[item['platform']]} · {item['window_hours']} 小时", "",
             f"- 发表：{published:%Y-%m-%d %H:%M %z}",
             f"- 采集：{captured:%Y-%m-%d %H:%M %z}，比 {item['window_hours']} 小时整{'晚' if late >= timedelta(0) else '早'} {abs(int(late.total_seconds() // 60))} 分钟",
             f"- 统计截止：{item.get('statistics_as_of') or '后台没标'}",
             f"- 对比：同平台、同窗口、更早发表的 {len(past)} 期" + ("" if len(past) >= 5 else "，不到 5 期，只当参考"), "",
             "| 指标 | 本期 | 往期中位数 |", "|---|---:|---:|"]
    for name, (label, unit) in METRICS.items():
        if name not in metrics:
            continue
        values = [p["metrics"][name] for p in past if p["metrics"].get(name) is not None]
        middle = round(statistics.median(values), 2) if values else None
        lines.append(f"| {label} | {show(metrics[name], unit)} | {show(middle, unit)} |")
    for top, label in (("likes", "赞播比"), ("comments", "评播比"), ("shares", "分播比"), ("saves", "藏播比")):
        now = ratio(metrics, top)
        values = [r for r in (ratio(p["metrics"], top) for p in past) if r is not None]
        if now is not None:
            lines.append(f"| {label} | {show(now, '%')} | {show(round(statistics.median(values), 2) if values else None, '%')} |")
    if item.get("drop_points"):
        lines += ["", "## 掉人或稳住的地方", ""] + [f"- {n['at']}：{n['what']}" for n in item["drop_points"]]
    lines += ["", "## 评论在说什么", ""]
    lines += [f"- {c}" for c in item["top_comments"]] if item.get("top_comments") else ["没抄到评论。没读到不等于没有。"]
    lines += ["", "## 判断", "", "（对照发布前的预测写：哪条说中了，哪条没有，依据是上面哪个数。）", ""]
    return "\n".join(lines)


def command_new(args):
    published = moment(args.published, "--published")
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{args.episode}-{args.platform}-{args.hours}h.json"
    if path.exists():
        raise Invalid(f"{path} 已经有了")
    keys = [k for k in METRICS if (k != "views" or args.platform == "xiaohongshu") and (k != "plays" or args.platform != "xiaohongshu")
            and (k != "coins" or args.platform == "bilibili")]
    skeleton = {"schema_version": 1, "episode": args.episode, "platform": args.platform, "window_hours": args.hours,
                "published_at": published.isoformat(), "captured_at": "填你抄数字的时间，例如 2026-01-06T18:05:00+08:00",
                "statistics_as_of": None, "metrics": {k: None for k in keys},
                "drop_points": [], "top_comments": [], "notes": ""}
    path.write_text(json.dumps(skeleton, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(path)


def command_check(args):
    files = [f for pattern in args.files for f in (sorted(glob.glob(pattern)) or [pattern])]
    failed = 0
    for file in files:
        try:
            read(file)
            print(f"通过  {file}")
        except (Invalid, OSError) as exc:
            failed += 1
            print(f"不通过  {exc}")
    return 1 if failed else 0


def command_report(args):
    text = report(args.file, args.history)
    if args.out:
        if args.out.exists():
            raise Invalid(f"{args.out} 已经有了。复盘只追加，不覆盖")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8", newline="\n")
        print(args.out)
    else:
        print(text)


def command_due(args):
    """发布记录：[{"episode", "platform", "published_at", "windows": [24, 72]}]。列出到点还没回执的。"""
    now = moment(args.now, "--now") if args.now else datetime.now(timezone.utc)
    have = set()
    if args.receipts and args.receipts.is_dir():
        for _, item in filled(args.receipts):
            have.add((item["episode"], item["platform"], item["window_hours"]))
    rows = []
    for entry in json.loads(args.posts.read_text(encoding="utf-8-sig")):
        require(entry.get("platform") in PLATFORMS, f"发布记录里的平台不认识：{entry.get('platform')}")
        for hours in entry.get("windows", WINDOWS):
            at = moment(entry["published_at"], "published_at") + timedelta(hours=hours)
            if (entry["episode"], entry["platform"], hours) not in have:
                rows.append((at, entry["episode"], PLATFORMS[entry["platform"]], hours))
    for at, episode, platform, hours in sorted(rows):
        print(f"{'到点了' if at <= now else '还没到'}  {episode}  {platform}  {hours} 小时  {at:%m-%d %H:%M %z}")
    if not rows:
        print("没有要补的检查")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", help="生成一份空回执")
    new.add_argument("--episode", required=True)
    new.add_argument("--platform", choices=tuple(PLATFORMS), required=True)
    new.add_argument("--hours", type=int, choices=WINDOWS, required=True)
    new.add_argument("--published", required=True, help="实际发表时间，带时区")
    new.add_argument("--out", type=Path, required=True)
    new.set_defaults(handler=command_new)
    check = commands.add_parser("check", help="校验回执")
    check.add_argument("files", nargs="+")
    check.set_defaults(handler=command_check)
    rep = commands.add_parser("report", help="出一页报告，和自己的往期比")
    rep.add_argument("file", type=Path)
    rep.add_argument("--history", type=Path, help="放往期回执的文件夹")
    rep.add_argument("--out", type=Path)
    rep.set_defaults(handler=command_report)
    due = commands.add_parser("due", help="列出到点还没做的检查")
    due.add_argument("posts", type=Path)
    due.add_argument("--receipts", type=Path)
    due.add_argument("--now", help="测试用，带时区的时间")
    due.set_defaults(handler=command_due)
    args = parser.parse_args()
    try:
        sys.exit(args.handler(args) or 0)
    except (Invalid, OSError, KeyError, json.JSONDecodeError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
