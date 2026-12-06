"""素材库：用户定稿以后，把那一版真正用到的图卡和排法收进来，下一期先从这里挑。越用越像这个账号。

  python library.py add "<本期>" --film output/成片.mp4 --topic "A 实验 / 真机踩坑" --lesson "示教用手机实景，比俯视相机生动"
  python library.py list                        有哪些卡、验证过没有、上一期用过什么；自带的示例也在里面
  python library.py list --type 曲线
  python library.py like 多组对比表 --why "用户原话"                            用户明说好，这一类直接算已验证
  python library.py reject 2026-12-01_找搭子/03_日历 --why "用户嫌花"      这张以后不再推荐
  python library.py note 2026-12-01_找搭子 "72 小时：0:59–1:40 掉人最多，连讲术语没换画面"
  python library.py sheet                       重新出总览图（要 Playwright）

库在项目里：series.yaml 旁边的 素材库/。不写进 skill，skill 更新冲不掉，真实截图也不会跟着 skill 公开。
除了 add，别的都要在项目文件夹里跑（脚本写全路径），或者加 --library；它靠往上找 series.yaml 认项目。
只收定稿。还没定稿的、返修里换掉的，不进来。同一期重新定稿，再跑一次 add 就换成新的。
在剪映里剪的没有 合成.json：用 --cards 卡片/步骤.html 卡片/双柱.html 指明用了哪几张。卡不是网页做的：写一份同样格式的 合成.json，图卡那条加 "type": "曲线卡"，再加 --case-only，只记排法。
每张卡的 <title> 写成「类型｜什么时候用」，查找和计数都靠它。
"""
from __future__ import annotations

from _common import ToolError, main_guard, run
from _subtitles import read_srt

import argparse
import datetime
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

SAMPLES = Path(__file__).resolve().parent.parent / "examples" / "cards"
MODES = {"full": "真人全屏", "frame": "真人竖框", "card": "卡片模式"}


def library_of(start, given=None):
    """素材库在哪。从给的位置往上找 series.yaml。"""
    if given:
        return Path(given).resolve()
    here = Path(start).resolve()
    for folder in (here, *here.parents):
        if (folder / "series.yaml").is_file():
            return folder / "素材库"
    return None


def need(library):
    if library is None:
        raise ToolError("往上没找到 series.yaml，不知道素材库放哪。在项目里运行，或者用 --library 写明文件夹")
    return library


def load(library):
    file = library / "目录.json" if library else None
    return json.loads(file.read_text(encoding="utf-8")) if file and file.is_file() else {"episodes": {}, "cards": []}


def kind(file):
    """卡的 <title>：「类型｜什么时候用」。"""
    match = re.search(r"<title>(.*?)</title>", file.read_text(encoding="utf-8"), re.S)
    name, _, use = (match[1] if match else "").partition("｜")
    return name.strip(), use.strip()


def looks(file):
    """长得一样、只是换了字和数字的卡，算同一张。大字贴纸一期十几张，留一张就够。"""
    text = re.sub(r"<!--.*?-->|<title>.*?</title>", "", file.read_text(encoding="utf-8"), flags=re.S)
    text = re.sub(r"(?<=>)[^<>{}]+(?=<)", "", text)
    return hashlib.sha1(re.sub(r"[^A-Za-z<>{}=;:]", "", re.sub(r"\d+(\.\d+)?", "", text)).encode()).hexdigest()


def needed(file):
    """一张卡用到的样式、脚本、图片、字体：同一个文件夹里、名字在卡里出现过的。样式里再引用的也算。"""
    folder, found, todo = file.parent, set(), [file]
    around = [f for f in folder.rglob("*") if f.is_file() and f.suffix.lower() not in (".html", ".mov", ".mp4")]
    while todo:
        text = todo.pop().read_text(encoding="utf-8", errors="replace")
        for f in around:
            if f not in found and f.relative_to(folder).as_posix() in text:
                found.add(f)
                if f.suffix.lower() in (".css", ".js", ".svg"):
                    todo.append(f)
    return found


def clock(t):
    return f"{int(t // 60)}:{t % 60:04.1f}"


def between(cues, start, end):
    """这一段里说的话。一条字幕算在它大半所在的那一段。"""
    return "，".join(text.replace("\n", "") for a, b, text in cues if min(b, end) - max(a, start) > 0.5 * (b - a))


def arrangement(plan, cues, total, titles):
    """画面怎么排的：版面一换、插画面一进出，就是一行。返回 (行, 每次画面有变化的时刻)。"""
    layout, inserts, overlays = plan.get("layout") or [{"from": 0, "mode": "full"}], plan.get("inserts", []), plan.get("overlays", [])
    cuts = sorted({0.0, total, *(row["from"] for row in layout), *(i[k] for i in inserts for k in ("from", "to"))})
    rows = []
    for start, end in zip(cuts, cuts[1:]):
        if end - start < 0.1 or start >= total:
            continue
        middle = (start + end) / 2
        shown = next((i for i in inserts if i["from"] <= middle < i["to"]), None)
        mode = ([row for row in layout if row["from"] <= middle] or layout[:1])[-1]
        picture = (f"插画面 {Path(shown['file']).stem}" + (f"，{shown['label']}" if shown.get("label") else "") + ("，带小窗" if shown.get("pip") else "")) if shown else \
            MODES[mode.get("mode", "full")] + (f"，推近 {mode['zoom']}" if mode.get("zoom", 1) != 1 else "")
        cards = [titles.get(Path(o["file"]).stem, Path(o["file"]).stem) for o in overlays if min(o["to"], end) - max(o["from"], start) > 0.3]
        rows.append((start, end, between(cues, start, end), picture, "、".join(dict.fromkeys(cards)) or "—"))
    return rows, sorted({*cuts, *(o["from"] for o in overlays)})


def write_case(library, episode, info, rows, changes):
    gap, at = max(((b - a, a) for a, b in zip(changes, changes[1:])), default=(0, 0))
    lines = [f"# {episode}", "", f"- 题材：{info['topic'] or '没写'}", f"- 成片：`{info['film']}`，{clock(info['seconds'])}", f"- 入库：{info['added']}",
             f"- 画面一共变了 {len(changes) - 2} 次，最长 {gap:.1f} 秒没变化（{clock(at)} 开始）" if rows else "- 在剪辑器里剪的，排法没有记录", "",
             "## 怎么排的", "", "| 成片时间 | 口播 | 画面 | 卡片、贴纸 |", "|---|---|---|---|"]
    lines += [f"| {clock(a)}–{clock(b)} | {said} | {picture} | {cards} |" for a, b, said, picture, cards in rows]
    lines += ["", "## 这期学到的", ""] + ([f"- {x}" for x in info["lessons"]] or ["（没写）"]) + ["", "## 发布后的数据", ""] + ([f"- {x}" for x in info["notes"]] or ["（还没有）"])
    folder = library / "案例"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{episode}.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def types(data):
    """按类型归在一起：{类型: {use, status, episodes, latest}}。在两期定稿里用过、没被否，或者用户明说过好，就算验证过。"""
    samples = dict(kind(file) for file in SAMPLES.glob("*.html"))
    found = {}
    for episode in sorted(data["episodes"], key=lambda e: (data["episodes"][e]["added"], e)):
        mine = [card for card in data["cards"] if card["episode"] == episode]
        for name in data["episodes"][episode]["types"]:
            same = [card for card in mine if card["type"] == name]
            good = [card for card in same if not card.get("rejected")]
            if same and not good:
                continue
            row = found.setdefault(name, {"use": samples.get(name, ""), "episodes": [], "latest": ""})
            row["episodes"].append(episode)
            if good:
                row["use"], row["latest"] = good[-1]["use"], good[-1]["id"]
    for name, row in found.items():
        row["status"] = "已验证" if len(row["episodes"]) >= 2 or name in data.get("liked", {}) else "试用"
    return found


def proven(data):
    return {name for name, row in types(data).items() if row["status"] == "已验证"}


def save(library, data):
    library.mkdir(parents=True, exist_ok=True)
    (library / "目录.json").write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    lines = ["# 素材库", "", "`library.py` 自动写的，别手改。只有用户定稿的版本才会进来。", "", "## 卡片", "", "| 类型 | 什么时候用 | 状态 | 用过的期 | 最近一张 |", "|---|---|---|---|---|"]
    liked = data.get("liked", {})
    for name, row in sorted(types(data).items()):
        latest = f"`卡片/{row['latest']}`" if row["latest"] else "用自带示例"
        lines.append(f"| {name} | {row['use']} | {row['status']}{'（用户说好）' if name in liked else ''} | {'、'.join(row['episodes'])} | {latest} |")
    rejected = [card for card in data["cards"] if card.get("rejected")]
    if rejected:
        lines += ["", "## 不要再用", "", "| 哪张 | 类型 | 为什么 |", "|---|---|---|"] + [f"| `{c['id']}` | {c['type']} | {c['rejected']} |" for c in rejected]
    lines += ["", "## 案例", "", "写方案表之前，看一眼同题材最近的两期。", "", "| 哪期 | 题材 | 时长 | 学到的 |", "|---|---|---|---|"]
    lines += [f"| [{name}](案例/{name.replace(' ', '%20')}.md) | {e['topic'] or '—'} | {clock(e['seconds'])} | {'；'.join(e['lessons']) or '—'} |"
              for name, e in sorted(data["episodes"].items(), key=lambda item: (item[1]["added"], item[0]), reverse=True)]
    (library / "目录.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def sheet(library):
    """总览图。没有 Playwright 就跳过，别的照常。"""
    cards = [library / "卡片" / card["id"] for card in load(library)["cards"] if not card.get("rejected")]
    if not cards:
        return None
    if importlib.util.find_spec("playwright") is None:
        return "没出总览图：这个 Python 没有 Playwright，换 series.yaml 里 cards 写的那个，再跑一次 library.py sheet"
    done = subprocess.run([sys.executable, "-X", "utf8", str(Path(__file__).with_name("render_overlay.py")), *map(str, cards), "--sheet", str(library / "总览.png"), "--force"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return str(library / "总览.png") if done.returncode == 0 else f"没出总览图：{done.stderr.strip()[-300:]}"


def add(args):
    episode = args.episode.resolve(strict=True)
    library = need(library_of(episode, args.library))
    if args.cards:
        plan_file = episode / "合成.json"
        plan = {"overlays": [{"file": (episode / card).resolve(strict=True), "from": 0, "to": 0} for card in args.cards]}
    elif (episode / args.plan).is_file():
        plan_file = (episode / args.plan).resolve()
        plan = json.loads(plan_file.read_text(encoding="utf-8-sig"))
    else:
        raise ToolError(f"{episode} 里没有 {args.plan}。在剪映里剪的，用 --cards 写明用了哪几张卡")
    film = (episode / args.film).resolve(strict=True)
    digest = hashlib.sha256(film.read_bytes()).hexdigest()
    data, name = load(library), args.name or episode.name
    was_proven, known = proven(data), {*types(data), *(kind(f)[0] for f in SAMPLES.glob("*.html"))}
    before = data["episodes"].get(name, {})
    seconds = float(json.loads(run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", film).stdout)["format"]["duration"])
    srt = film.with_suffix(".srt")
    cues = read_srt(srt) if srt.is_file() else []

    wanted = {x.strip() for x in args.only.split(",")} if args.only else None
    chosen, lost, unnamed, titles = [], [], [], {}
    for overlay in plan.get("overlays", []):
        source = (plan_file.parent / overlay["file"]).with_suffix(".html")
        if wanted is not None and source.stem not in wanted:
            continue
        if args.case_only or not source.is_file():
            titles[source.stem] = overlay.get("type") or (kind(source)[0] if source.is_file() else "") or source.stem
            lost.append(source.stem)
            continue
        what, use = kind(source)
        titles[source.stem] = what or source.stem
        if not what or not use:
            unnamed.append(source.name)
        chosen.append({"source": source, "type": what, "use": use, "from": overlay["from"], "to": overlay["to"]})
    if wanted and (missing := wanted - {c["source"].stem for c in chosen}):
        raise ToolError(f"合成.json 里没有这几张：{'、'.join(sorted(missing))}")
    if unnamed:
        raise ToolError("这几张卡没写清类型，先在 <title> 里写成「类型｜什么时候用」（同类的沿用库里和示例里已有的叫法）：\n  " + "\n  ".join(dict.fromkeys(unnamed)))

    kept, seen = [], {}
    for card in chosen:
        key = (card["type"], looks(card["source"]))
        if key in seen:
            if card["source"].stem not in (seen[key]["id"].split("/")[-1].removesuffix(".html"), *seen[key]["same"]):
                seen[key]["same"].append(card["source"].stem)
            continue
        entry = {"id": f"{name}/{card['source'].name}", "type": card["type"], "use": card["use"], "episode": name, "from": round(card["from"], 2), "to": round(card["to"], 2),
                 "said": between(cues, card["from"], card["to"]), "same": [], "content": hashlib.sha1(card["source"].read_bytes()).hexdigest()}
        seen[key] = entry
        kept.append((entry, card["source"]))
    if not kept and plan.get("overlays") and not args.case_only:
        raise ToolError("一张卡都没收进来：图卡旁边没有同名的 .html。只想记下排法，加 --case-only")

    target, fresh = library / "卡片" / name, library / "卡片" / f".{name}.new"
    shutil.rmtree(fresh, ignore_errors=True)
    for entry, source in kept:
        for file in (source, *needed(source)):
            copy = fresh / file.relative_to(source.parent)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, copy)
    shutil.rmtree(target, ignore_errors=True)
    if fresh.is_dir():
        fresh.rename(target)

    reasons = {(card["id"], card["content"]): card["rejected"] for card in data["cards"] if card.get("rejected")}  # 卡改过了，以前的否决就不算了
    data["cards"] = [card for card in data["cards"] if card["episode"] != name]
    data["cards"] += [{**entry, **({"rejected": reasons[entry["id"], entry["content"]]} if (entry["id"], entry["content"]) in reasons else {})} for entry, _ in kept]
    info = {"topic": args.topic or before.get("topic", ""), "film": film.relative_to(episode).as_posix() if film.is_relative_to(episode) else film.name, "sha256": digest,
            "seconds": round(seconds, 1), "added": datetime.date.today().isoformat(),
            "lessons": args.lesson or before.get("lessons", []), "notes": before.get("notes", []),
            "types": list(dict.fromkeys(titles.values()))}
    data["episodes"][name] = info
    rows, changes = arrangement(plan, cues, seconds, titles) if not args.cards else ([], [0.0, seconds])
    info["rows"], info["changes"] = rows, [round(x, 2) for x in changes]
    write_case(library, name, info, rows, changes)
    save(library, data)
    state = types(data)
    print(json.dumps({"library": str(library), "replaced": bool(before) and before.get("sha256") != digest, "cards": len(kept), "same_look_merged": sum(len(e["same"]) for e, _ in kept),
                      "not_collected": lost, "newly_proven": sorted(proven(data) - was_proven), "first_time": sorted(t for t, row in state.items() if row["episodes"] == [name]),
                      "unknown_names": sorted(set(info["types"]) - known), "case": str(library / "案例" / f"{name}.md"), "overview": sheet(library)},
                     ensure_ascii=False, indent=1))


def find_episode(data, name):
    if name not in data["episodes"]:
        raise ToolError(f"库里没有「{name}」。有这些：{'、'.join(data['episodes']) or '还没有'}")
    return data["episodes"][name]


def like(args):
    library = need(library_of(Path.cwd(), args.library))
    data = load(library)
    if args.type not in types(data):
        raise ToolError(f"定稿里还没用过「{args.type}」。用过的有：{'、'.join(types(data)) or '还没有'}")
    data.setdefault("liked", {})[args.type] = args.why
    save(library, data)
    print(json.dumps({"type": args.type, "status": "已验证", "why": args.why}, ensure_ascii=False))


def reject(args):
    library = need(library_of(Path.cwd(), args.library))
    data = load(library)
    card = next((c for c in data["cards"] if args.card in (c["id"], c["id"].removesuffix(".html"))), None)
    if card is None:
        raise ToolError(f"库里没有 {args.card}。写成「哪期/卡名」，用 list 查")
    card["rejected"] = args.why
    save(library, data)
    print(json.dumps({"rejected": card["id"], "type": card["type"], "why": args.why}, ensure_ascii=False))


def note(args):
    library = need(library_of(Path.cwd(), args.library))
    data = load(library)
    info = find_episode(data, args.episode)
    info["notes"].append(args.text)
    write_case(library, args.episode, info, info["rows"], info["changes"])
    save(library, data)
    print(json.dumps({"case": str(library / "案例" / f"{args.episode}.md"), "notes": info["notes"]}, ensure_ascii=False))


def show(args):
    library = library_of(Path.cwd(), args.library)
    data = load(library)
    state = types(data)
    match = lambda name, use: not args.type or args.type in name or args.type in use
    if library is None:
        print("没找到项目：从当前文件夹往上没有 series.yaml。到项目文件夹里跑，或者加 --library。下面只有自带示例。")
    else:
        print(f"素材库：{library if data['episodes'] else '还没有，定稿一期以后就有了'}")
    for name, row in sorted(state.items(), key=lambda item: (item[1]["status"] != "已验证", item[0])):
        if match(name, row["use"]):
            print(f"[{row['status']}] {name}｜{row['use']}  用过 {len(row['episodes'])} 期  {library / '卡片' / row['latest'] if row['latest'] else SAMPLES / f'{name}.html'}")
    print("\n自带示例（库里还没有的类型）：")
    for file in sorted(SAMPLES.glob("*.html")):
        name, use = kind(file)
        if name not in state and match(name, use):
            bad = next((c["rejected"] for c in data["cards"] if c["type"] == name and c.get("rejected")), None)
            print(f"[示例] {name}｜{use}  {file}" + (f"  （这一类用过一次，用户说：{bad}）" if bad else ""))
    if data["episodes"]:
        last = max(data["episodes"], key=lambda e: (data["episodes"][e]["added"], e))
        print(f"\n上一期（{last}）用过：{'、'.join(data['episodes'][last]['types'])}。同一种卡别连着两期当主角。")
    for card in data["cards"]:
        if card.get("rejected") and match(card["type"], card["use"]):
            print(f"[不要再用] {card['type']}  {card['id']}：{card['rejected']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--library", type=Path, help="素材库文件夹，默认是 series.yaml 旁边的 素材库")
    put = commands.add_parser("add", parents=[shared], help="用户定稿以后，收这一期")
    put.add_argument("episode", type=Path, help="本期文件夹")
    put.add_argument("--film", type=Path, required=True, help="定稿的成片，相对本期文件夹")
    put.add_argument("--plan", type=Path, default=Path("合成.json"), help="定稿用的 合成.json，相对本期文件夹")
    put.add_argument("--topic", default="", help="题材，照抄剪辑方案模板第三节的小节名，例如 \"A 实验 / 真机踩坑\"")
    put.add_argument("--lesson", action="append", default=[], help="这期返修学到的，一句一条，可以写多次。重新入库时写了就整组换掉")
    put.add_argument("--name", help="库里叫什么，默认用本期文件夹的名字")
    put.add_argument("--cards", type=Path, nargs="+", help="没有 合成.json 时，直接写明这几张卡的 .html")
    put.add_argument("--case-only", action="store_true", help="只记排法，不收卡")
    put.add_argument("--only", help="只收这几张卡，逗号隔开（不写 .html）")
    put.set_defaults(handler=add)
    look = commands.add_parser("list", parents=[shared], help="有哪些卡可以用")
    look.add_argument("--type", help="只看类型或用途里带这个词的")
    look.set_defaults(handler=show)
    good = commands.add_parser("like", parents=[shared], help="用户明说好的那一类，直接算已验证")
    good.add_argument("type")
    good.add_argument("--why", required=True, help="用户原话")
    good.set_defaults(handler=like)
    drop = commands.add_parser("reject", parents=[shared], help="用户否掉的卡，以后不再推荐")
    drop.add_argument("card", help="哪期/卡名")
    drop.add_argument("--why", required=True)
    drop.set_defaults(handler=reject)
    write = commands.add_parser("note", parents=[shared], help="发布后的数据，记到案例里")
    write.add_argument("episode")
    write.add_argument("text")
    write.set_defaults(handler=note)
    picture = commands.add_parser("sheet", parents=[shared], help="重新出总览图")
    picture.set_defaults(handler=lambda args: print(sheet(need(library_of(Path.cwd(), args.library))) or "库里还没有卡"))
    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main_guard(main)
