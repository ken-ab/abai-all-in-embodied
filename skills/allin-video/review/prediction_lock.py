"""锁住发布前写的预测，复盘时先校验没被改过。

  python prediction_lock.py lock   复盘/预测/Day43.md
  python prediction_lock.py verify 复盘/预测/Day43.md

「预测段」是单独一行的二级标题 ## 预测、## 预测 v1、## 预测 v2 …（或 ## Prediction），到下一个二级标题为止。
代码块里的同名文字不算。锁存在同一个文件夹的 .prediction-locks.json，跟预测一起保存。

退出码：0 正常；1 锁过的段落被改或被删；2 用法不对、文件不在、没有预测段；3 从来没锁过。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

LOCK_NAME = ".prediction-locks.json"
HEADING = re.compile(r"^## (?:预测|Prediction)(?:\s+v\d+)?(?:\s*[（(].*[)）])?\s*$")
LOOSE = ("## 预测", "## Prediction")  # 早期的锁按开头匹配，校验旧文件时还要认


def sections(text, strict=True):
    """按出现顺序返回 (标题, sha256)。"""
    found, current, fence = [], None, None
    for line in text.splitlines():
        mark = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if strict and mark:
            if fence is None:
                fence = mark[1][0]
            elif mark[1][0] == fence:
                fence = None
        if line.startswith("## ") and fence is None:
            current = None
            if HEADING.match(line) if strict else line.startswith(LOOSE):
                current = [line]
                found.append((line.strip(), current))
                continue
        if current is not None:
            current.append(line)
    return [(heading, hashlib.sha256(("\n".join(lines).rstrip() + "\n").encode("utf-8")).hexdigest())
            for heading, lines in found]


def changed(locked, text):
    """锁过的每一段，现在还能不能找到一字不差的原文。"""
    available = sections(text) + sections(text, strict=False)
    headings = {heading for heading, _ in available}
    problems = []
    for entry in locked:
        if entry["heading"] not in headings:
            problems.append(f"锁过的段落不见了：{entry['heading']}")
        elif (entry["heading"], entry["sha256"]) not in available:
            problems.append(f"锁过的段落被改了：{entry['heading']}")
    return problems


def main(argv):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if len(argv) != 3 or argv[1] not in {"lock", "verify"}:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    command, path = argv[1], Path(argv[2]).expanduser().resolve()
    if not path.is_file():
        print(f"找不到文件：{path}", file=sys.stderr)
        return 2
    text = path.read_text(encoding="utf-8")
    current = sections(text)
    lock_path = path.parent / LOCK_NAME
    locks = json.loads(lock_path.read_text(encoding="utf-8")) if lock_path.exists() else {}
    locked = locks.get(path.name, {}).get("sections", [])
    problems = changed(locked, text)
    if command == "verify" and not locked:
        print(f"{path.name} 从来没锁过，没法确认预测有没有改过", file=sys.stderr)
        return 3
    if problems:
        print("\n".join(problems), file=sys.stderr)
        if command == "lock":
            print("不重新锁。要重做预测就另写一个 _redo 文件，原来的留着", file=sys.stderr)
        return 1
    if command == "verify":
        print(f"没改过：{path.name}，共 {len(locked)} 段")
        return 0
    if not current:
        print(f"{path.name} 里没有「## 预测」这样单独一行的标题", file=sys.stderr)
        return 2
    known = {(entry["heading"], entry["sha256"]) for entry in locked}
    added = [(h, d) for h, d in current if (h, d) not in known]
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    locked += [{"heading": h, "sha256": d, "locked_at": now} for h, d in added]
    locks[path.name] = {"sections": locked}
    temporary = lock_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(locks, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    temporary.replace(lock_path)
    print(f"锁住 {len(added)} 段：{path.name}，共 {len(locked)} 段")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
