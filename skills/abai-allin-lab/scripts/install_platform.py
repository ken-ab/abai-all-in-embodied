#!/usr/bin/env python3
"""把 B601 采集平台装到一个文件夹，或者把装过的更新到新版。只复制文件，不连机械臂，不装任何库。

    python scripts/install_platform.py D:\\b601            装，或更新
    python scripts/install_platform.py D:\\b601 --check    只说会改什么，不动文件

更新时不碰你自己的东西：rig/local.yaml、state、runtime、.venv-lerobot、自己建的任务、录像。
你改过的平台文件会先备份到 state/backup/update-时间/，再换成新版。

退出码：0 正常，1 装不了，2 用法不对。
"""

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "b601"
MANIFEST = Path("state") / "installed.json"
EXAMPLE = "tasks/tissue-pick/"  # 示例任务只在第一次放进去，以后归用户


class InstallError(RuntimeError):
    """给用户看的中文报错，不带堆栈。"""


def content(path):
    """cmd 要 CRLF、sh 要 LF 才能跑。下载方式不同，换行可能变了，这里统一。"""
    data = path.read_bytes()
    if path.suffix in (".cmd", ".sh"):
        data = data.replace(b"\r\n", b"\n")
        if path.suffix == ".cmd":
            data = data.replace(b"\n", b"\r\n")
    return data


def sha(data):
    return hashlib.sha256(data).hexdigest()


def package():
    """{相对路径: 内容}"""
    files = {}
    for path in sorted(SOURCE.rglob("*")):
        name = path.relative_to(SOURCE).as_posix()
        if path.is_file() and "__pycache__" not in name and not name.startswith(("state/", "runtime/", ".venv")) and name != "rig/local.yaml":
            files[name] = content(path)
    if "setup.cmd" not in files:
        raise InstallError(f"skill 里的平台文件不全：{SOURCE}。重新装一次这个 skill。")
    return files


def installed(target):
    """上次装了哪些文件：{相对路径: sha256}。没装过是 None。"""
    file = target / MANIFEST
    if file.is_file():
        return json.loads(file.read_text(encoding="utf-8"))["files"]
    if target.is_dir() and any(target.iterdir()):
        raise InstallError(f"{target} 里已经有别的东西。换一个空文件夹，或者写一个还没有的名字。")
    if target.exists() and not target.is_dir():
        raise InstallError(f"{target} 是个文件，要写文件夹。")
    return None


def plan(target, files, old):
    """(要写的, 写之前要备份的, 新版不要了的)"""
    write, backup = [], []
    for name, data in files.items():
        here = target / name
        if old is not None and name.startswith(EXAMPLE):
            continue
        if here.is_file():
            now = sha(here.read_bytes())
            if now == sha(data):
                continue
            if now != (old or {}).get(name):
                backup.append(name)
        write.append(name)
    stale = [name for name in old or {} if name not in files and not name.startswith(EXAMPLE) and (target / name).is_file()]
    return write, backup, stale


def install(target, *, check=False):
    target = Path(os.path.abspath(target))
    if bad := sorted(set(str(target)) & set("%!&^")):
        raise InstallError(f"路径里有 {' '.join(bad)}，启动脚本会出错。换一个没有这些符号的文件夹。")
    if target == SOURCE or target.is_relative_to(SOURCE.parent):
        raise InstallError("不要装在 skill 自己的文件夹里，更新 skill 时会被冲掉。")
    files, old = package(), installed(target)
    write, backup, stale = plan(target, files, old)
    kept = target / "state" / "backup" / f"update-{datetime.now():%Y%m%d-%H%M%S}"
    if not check:
        for name in backup + stale:
            (kept / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target / name, kept / name)
        for name in write:
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            (target / name).write_bytes(files[name])
        for name in stale:
            (target / name).unlink()
        (target / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
        (target / MANIFEST).write_text(json.dumps({"files": {name: sha(data) for name, data in files.items()}}, ensure_ascii=False, indent=1) + "\n",
                                       encoding="utf-8", newline="\n")
    return {"new": old is None, "write": write, "backup": backup, "stale": stale, "kept": kept}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="install_platform.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", help="装到哪个文件夹，例如 D:\\b601")
    parser.add_argument("--check", action="store_true", help="只说会改什么，不动文件")
    args = parser.parse_args(argv)
    try:
        done = install(args.target, check=args.check)
    except (InstallError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    will = "会" if args.check else "已"
    if not done["new"] and not done["write"] and not done["stale"]:
        print("已经是这一版，没有要改的。")
        return 0
    print(f"{will}{'装上' if done['new'] else '更新'} {len(done['write'])} 个文件：{os.path.abspath(args.target)}")
    for title, names in (("你改过的，先备份再换", done["backup"]), ("新版不要了，挪进备份", done["stale"])):
        if names:
            print(f"{title}：\n  " + "\n  ".join(names))
    if done["backup"] or done["stale"]:
        print(f"备份在：{done['kept']}")
    if os.name != "nt":
        print("注意：平台只能在 Windows 上运行。")
    if not args.check:
        print("下一步：双击这个文件夹里的 setup.cmd。" if done["new"] else "正开着的采集页要关掉重开，才用上新版。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
