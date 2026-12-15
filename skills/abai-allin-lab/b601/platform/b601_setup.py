"""First-time setup on a new PC: find the hardware, write rig/local.yaml, put the shortcuts on the desktop.

    setup.cmd                               double-click (installs the Python packages first if needed)
    python platform/b601_setup.py           the same, once a Python with LeRobot exists
    python platform/b601_setup.py --check   only report what is found: writes nothing, opens no camera

Steps, each saying what it found and what to do when something is missing:
  1. Python packages (platform/requirements.txt)
  2. runtime folder: PCANBasic.dll (PEAK driver) and ffmpeg.exe, gathered into <repo>/runtime/ when needed
  3. follower (PCAN-USB adapter) and leader (CH340 serial port, COMx)
  4. the two USB cameras: their pictures are shown, you say which one is the wrist camera
  5. arm calibration files (LeRobot; made once per arm with Seeed's calibration)
  6. where recordings go, an optional first task of your own
  7. rig/local.yaml (git-ignored), state/python.txt, desktop shortcuts
Nothing here powers or moves the arm.
"""

import argparse
import base64
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from b601_task import PLATFORM, REPO, STATE_DIR, TASKS_DIR, ConfigError, available_tasks

LOCAL_RIG = REPO / "rig" / "local.yaml"
PYTHON_FILE = STATE_DIR / "python.txt"
REQUIREMENTS = PLATFORM / "requirements.txt"
DEFAULT_DATA = Path.home() / "Documents" / "B601-data"
# import name -> what it is (pip names are in requirements.txt)
MODULES = {"lerobot": "LeRobot（Seeed 分支）", "lerobot_robot_seeed_b601": "B601 从臂插件",
           "lerobot_teleoperator_rebot_arm_102": "102 主臂插件", "motorbridge": "电机通信",
           "cv2": "OpenCV", "yaml": "PyYAML", "serial": "pyserial", "psutil": "psutil", "av": "PyAV", "pyarrow": "pyarrow",
           "msgpack": "msgpack", "websockets": "websockets", "PIL": "Pillow", "numpy": "numpy"}
CH340 = (0x1A86, 0x7523)          # reBot Arm 102 leader's USB serial chip
PCAN_USB = "USB\\VID_0C72"        # PEAK PCAN-USB
FOLLOWER_TYPE, LEADER_TYPE = "seeed_b601_rs_follower", "rebot_arm_102_leader"
VIDEO_INTERFACE = "#{65e8773d-8f56-11d0-a3b9-00a0c9223196}"
SHORTCUTS = (("B601 采集平台", "episode-viewer.cmd", "--page capture", "B601 现场采集页（点「手机」用手机扫码打开）"),)


# ---------------------------------------------------------------- small helpers

def say(text=""):
    print(text, flush=True)


def step(number, title):
    say(f"\n[{number}] {title}")


def ask(question, default="", *, yes=False):
    """input() with a default; --yes answers every question with its default."""
    if yes:
        say(f"    {question} {default}")
        return default
    try:
        answer = input(f"    {question}" + (f" [{default}] " if default else " ")).strip()
    except EOFError:
        answer = ""
    return answer or default


def ask_yes(question, default=True, *, yes=False):
    answer = ask(question + (" (Y/n)" if default else " (y/N)"), "", yes=yes).lower()
    return default if not answer else answer.startswith("y") or answer == "是"


def ask_number(question, numbers, default=None, *, yes=False):
    """One of `numbers`. Without a default it asks until it gets one; None when nobody can answer (--yes, no keyboard)."""
    while True:
        if yes:
            say(f"    {question} {default or '（没有人回答，不替你选）'}")
            return default
        try:
            answer = input(f"    {question}" + (f" [{default}] " if default else " ")).strip() or default
        except EOFError:
            return default
        if answer in numbers:
            return answer
        say(f"    看弹出来的画面，输入 {'、'.join(numbers)} 里的一个。")


def yaml_str(value):
    """A single-quoted YAML scalar: backslashes, & and Chinese stay literal."""
    return "'" + str(value).replace("'", "''") + "'"


def slashes(path):
    return str(path).replace("\\", "/")


def powershell(script, timeout=60):
    """Run a PowerShell script (encoded, so quotes and Chinese survive); stdout, or None on failure."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                capture_output=True, timeout=timeout,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8", "replace")


def ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


# ---------------------------------------------------------------- 1. packages

def missing_modules():
    return {name: label for name, label in MODULES.items() if importlib.util.find_spec(name) is None}


# ---------------------------------------------------------------- 2. runtime (PCAN, FFmpeg)

def runtime_candidates():
    found = []
    try:
        from b601_task import load_rig
        if load_rig().get("runtime"):
            found.append(Path(load_rig().runtime))
    except ConfigError:
        pass
    for value in (os.environ.get("B601_RUNTIME"), REPO / "runtime"):
        if value and Path(value) not in found:
            found.append(Path(value))
    return found


def find_pcan(runtimes):
    candidates = [r / "pcan/x64/PCANBasic.dll" for r in runtimes]
    windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidates += [windir / "System32/PCANBasic.dll",
                   Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PEAK-System/PCAN-Basic API/x64/PCANBasic.dll"]
    return next((p for p in candidates if p.is_file()), None)


def find_ffmpeg(runtimes):
    candidates = [r / "ffmpeg/ffmpeg.exe" for r in runtimes]
    if shutil.which("ffmpeg"):
        candidates.append(Path(shutil.which("ffmpeg")))
    winget = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/WinGet/Packages"
    if winget.is_dir():
        candidates += sorted(winget.glob("Gyan.FFmpeg*/*/bin/ffmpeg.exe"), reverse=True)
    return next((p for p in candidates if p.is_file()), None)


def runtime_for(pcan, ffmpeg):
    """A folder with pcan/x64/PCANBasic.dll and ffmpeg/ffmpeg.exe: an existing one, else <repo>/runtime."""
    for runtime in {pcan.parents[2] if pcan else None, ffmpeg.parents[1] if ffmpeg else None} - {None}:
        if (runtime / "pcan/x64/PCANBasic.dll").is_file() and (runtime / "ffmpeg/ffmpeg.exe").is_file():
            return runtime, False
    return REPO / "runtime", True


def gather_runtime(target, pcan, ffmpeg):
    """Copy PCANBasic.dll and FFmpeg (with any DLLs beside it) into target."""
    if pcan and pcan != target / "pcan/x64/PCANBasic.dll":
        (target / "pcan/x64").mkdir(parents=True, exist_ok=True)
        shutil.copy2(pcan, target / "pcan/x64/PCANBasic.dll")
    if ffmpeg and ffmpeg != target / "ffmpeg/ffmpeg.exe":
        (target / "ffmpeg").mkdir(parents=True, exist_ok=True)
        for item in [ffmpeg, *ffmpeg.parent.glob("*.dll")]:
            shutil.copy2(item, target / "ffmpeg" / item.name)


# ---------------------------------------------------------------- 3. arms

def serial_ports():
    """[(COMx, description, is_ch340)]"""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    return [(p.device, p.description or "", (p.vid, p.pid) == CH340) for p in list_ports.comports()]


def pcan_adapter_present():
    out = powershell("Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
                     f"Where-Object {{ $_.InstanceId -like '{PCAN_USB}*' }} | "
                     "ForEach-Object { $_.Status }")
    if out is None:
        return None
    return [line.strip() for line in out.splitlines() if line.strip()]


# ---------------------------------------------------------------- 4. cameras

def parse_dshow(text):
    """FFmpeg's `-sources dshow` lines -> [{index, id, name, video}]. The index counts every listed device in
    order, as OpenCV's DirectShow index does (video devices come first); id is the USB instance ID or None."""
    devices = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("@device_"):
            continue
        moniker, _, rest = line.partition(" [")
        name, _, kind = rest.rpartition("] ")
        instance = None
        if moniker.lower().startswith("@device_pnp_\\\\?\\usb#") and VIDEO_INTERFACE in moniker.lower():
            pnp = moniker[len("@device_pnp_\\\\?\\"):moniker.lower().index(VIDEO_INTERFACE)]
            instance = pnp.replace("#", "\\").upper()
        devices.append({"index": len(devices), "id": instance, "name": name, "video": kind.strip() == "(video)"})
    return devices


def usb_cameras(ffmpeg):
    try:
        text = subprocess.run([str(ffmpeg), "-hide_banner", "-sources", "dshow"], capture_output=True, timeout=10,
                              encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = [d for d in parse_dshow(text) if d["video"] and d["id"]]
    # A laptop's own camera last, so numbers 1 and 2 are the external pair.
    return sorted(found, key=lambda d: "integrated" in d["name"].lower() or "内置" in d["name"])


def camera_sheet(cameras, path):
    """One picture of each camera side by side, numbered 1, 2, ...; opened for the operator. True if shown."""
    import cv2
    import numpy as np
    tiles = []
    for number, camera in enumerate(cameras, 1):
        capture = cv2.VideoCapture(camera["index"], cv2.CAP_DSHOW)
        frame = None
        for _ in range(15):      # the first frames are often dark
            ok, image = capture.read()
            if ok:
                frame = image
        capture.release()
        tile = np.full((360, 480, 3), 40, np.uint8) if frame is None else cv2.resize(frame, (480, 360))
        cv2.rectangle(tile, (0, 0), (90, 80), (0, 0, 0), -1)
        cv2.putText(tile, str(number), (18, 66), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (0, 255, 255), 5)
        if frame is None:
            cv2.putText(tile, "no picture", (150, 190), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 255), 2)
        tiles.append(tile)
    ok, jpeg = cv2.imencode(".jpg", np.hstack(tiles))
    if not ok:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(jpeg.tobytes())      # cv2.imwrite fails silently on non-ASCII paths
    os.startfile(path)
    return True


# ---------------------------------------------------------------- 5. calibration

def calibration_dir():
    try:
        from lerobot.utils.constants import HF_LEROBOT_CALIBRATION
        return Path(HF_LEROBOT_CALIBRATION)
    except Exception:
        return Path.home() / ".cache/huggingface/lerobot/calibration"


def calibrations(kind, device_type):
    folder = calibration_dir() / kind / device_type
    return sorted(p.stem for p in folder.glob("*.json")) if folder.is_dir() else []


# ---------------------------------------------------------------- 7. outputs

def rig_text(*, python, runtime, leader_port, follower_id, leader_id, wrist, overhead, wrist_rotation,
             default_task, data_root, made=None):
    made = made or datetime.now().strftime("%Y-%m-%d %H:%M")
    return f"""# 本机硬件配置（setup.cmd 生成于 {made}，不进仓库）
#
# 平台从这里读本机的端口、相机、运行时和数据目录。主臂换了 USB 口就重新运行 setup.cmd，也可以直接改这里。
# 每一项的说明见 rig/example.yaml。

schema: 1
name: local

python: {yaml_str(slashes(python))}
runtime: {yaml_str(slashes(runtime))}      # 里面要有 pcan/x64/PCANBasic.dll 和 ffmpeg/ffmpeg.exe

follower:                          # B601-RS 从臂，PCAN-USB
  port: can0@1000000
  id: {yaml_str(follower_id)}
leader:                            # reBot Arm 102 主臂，CH340 串口（换 USB 口编号会变）
  port: {yaml_str(leader_port)}
  baudrate: 1000000
  id: {yaml_str(leader_id)}

cameras:
  common: {{type: opencv, backend: 700, fourcc: MJPG, width: 640, height: 480, fps: 30}}   # 700 = DirectShow
  rotation: {{wrist: {int(wrist_rotation)}, overhead: 0}}
  # 相机的 USB 实例 ID。任务有俯视参考图时只拿它挑出这型号的两台，哪台是俯视按画面认，拔插、换口、重启都不用管；
  # 没有参考图的任务按这里的 ID 认，换了口要重新运行 setup.cmd。
  layouts:
    - name: setup.cmd 检测到的接法
      wrist: [{yaml_str(wrist)}]
      overhead: [{yaml_str(overhead)}]

web:
  port: 11024                      # 现场采集页 http://127.0.0.1:11024/capture；点「手机」后手机也走这个端口

default_task: {yaml_str(default_task)}
data_root: {yaml_str(slashes(data_root))}     # 录像放 <data_root>/<任务名>/recordings/
"""


def previous_rig():
    """rig/local.yaml from the last run ({} when there is none): the folder, the task and the web port stay."""
    try:
        import yaml
        return yaml.safe_load(LOCAL_RIG.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def with_previous(text, old):
    """The new rig text with what setup does not detect kept from the last run: the web port, the per-task folders
    and every other top-level item a person added (extra_programs, ...). Running setup again after changing USB
    ports must not drop them; the folder and the task are asked again in step 6."""
    import yaml
    if port := (old.get("web") or {}).get("port"):
        text = text.replace("  port: 11024 ", f"  port: {int(port)} ")
    if old.get("task_data_roots"):
        text += "task_data_roots: " + json.dumps(old["task_data_roots"], ensure_ascii=False) + "\n"
    written = set(yaml.safe_load(text) or {})
    kept = {key: value for key, value in old.items() if key not in written and value not in (None, {}, [])}
    if kept:
        text += ("\n# 上次 rig/local.yaml 里另外写的，setup.cmd 原样留着（注释没带过来，原文件在 state/backup/）\n"
                 + yaml.safe_dump(kept, allow_unicode=True, sort_keys=False, default_flow_style=False, width=1000))
    return text


def make_shortcuts():
    lines = ["$sh = New-Object -ComObject WScript.Shell", "$desk = [Environment]::GetFolderPath('Desktop')"]
    for name, script, arguments, description in SHORTCUTS:
        lines += [f"$l = $sh.CreateShortcut((Join-Path $desk {ps_quote(name + '.lnk')}))",
                  f"$l.TargetPath = {ps_quote(PLATFORM / script)}",
                  f"$l.Arguments = {ps_quote(arguments)}",
                  f"$l.WorkingDirectory = {ps_quote(PLATFORM)}",
                  "$l.IconLocation = \"$env:SystemRoot\\System32\\imageres.dll,18\"",
                  "$l.WindowStyle = 7",
                  f"$l.Description = {ps_quote(description)}",
                  "$l.Save()"]
    lines.append("'ok'")
    return powershell("\n".join(lines)) is not None


# ---------------------------------------------------------------- the run

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only report; write nothing, open no camera")
    parser.add_argument("--yes", action="store_true", help="answer every question with its default")
    args = parser.parse_args(argv)
    check, yes = args.check, args.yes
    problems = []
    say("B601 采集平台 · 本机配置" + ("（只检查，不写任何文件）" if check else ""))
    say(f"平台文件夹：{REPO}")
    say(f"Python：{sys.executable}")

    step(1, "Python 库")
    missing = missing_modules()
    if missing and not check and ask_yes(f"缺 {'、'.join(missing.values())}。现在用 pip 安装 {REQUIREMENTS.name}？",
                                         yes=yes):
        subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(REQUIREMENTS)])
        importlib.invalidate_caches()
        missing = missing_modules()
    if missing:
        problems.append(f"缺 Python 库：{'、'.join(missing.values())}。运行：\n"
                        f"      \"{sys.executable}\" -m pip install -r \"{REQUIREMENTS}\"")
        say(f"    缺：{'、'.join(missing.values())}")
    else:
        say("    齐了。")

    step(2, "运行时：PCAN 驱动和 FFmpeg")
    runtimes = runtime_candidates()
    pcan, ffmpeg = find_pcan(runtimes), find_ffmpeg(runtimes)
    winget = shutil.which("winget")            # not on every Windows; without it there is nothing to offer
    if ffmpeg is None and not check and winget and ask_yes("没找到 FFmpeg（录像和认相机要用）。用 winget 安装？",
                                                             yes=yes):
        subprocess.run([winget, "install", "-e", "--id", "Gyan.FFmpeg", "--accept-source-agreements",
                        "--accept-package-agreements"])
        ffmpeg = find_ffmpeg(runtimes)
    say(f"    PCANBasic.dll：{pcan or '没找到'}")
    say(f"    ffmpeg.exe：{ffmpeg or '没找到'}")
    if pcan is None:
        problems.append("没找到 PCANBasic.dll：装 PEAK 的 PCAN-USB 驱动（https://www.peak-system.com/ → "
                        "Downloads → PCAN-Basic），装好后重新运行 setup.cmd。")
    if ffmpeg is None:
        problems.append("没找到 FFmpeg：运行 winget install -e --id Gyan.FFmpeg，再重新运行 setup.cmd。"
                        if winget else
                        "没找到 FFmpeg，这台电脑也没有 winget：从 https://www.gyan.dev/ffmpeg/builds/ 下载 release "
                        f"essentials，把里面的 ffmpeg.exe 放进 {REPO / 'runtime' / 'ffmpeg'}，再重新运行 setup.cmd。")
    runtime, needs_copy = runtime_for(pcan, ffmpeg)
    if needs_copy and (pcan or ffmpeg):
        say(f"    {'会' if check else '要'}把它们放进 {runtime}（平台从一个运行时目录里找这两样）")
        if not check:
            gather_runtime(runtime, pcan, ffmpeg)
    say(f"    运行时目录：{runtime}")

    step(3, "机械臂")
    adapter = pcan_adapter_present()
    if adapter is None:
        say("    从臂 PCAN-USB：没能查询")
    elif not adapter:
        say("    从臂 PCAN-USB：没检测到（插上 USB、接上电源后再试）")
        problems.append("没检测到从臂的 PCAN-USB 适配器。")
    else:
        say(f"    从臂 PCAN-USB：在（{'、'.join(adapter)}）")
    ports = serial_ports()
    ch340 = [p for p in ports if p[2]]
    if len(ch340) == 1:
        leader_port = ch340[0][0]
        say(f"    主臂：{leader_port}（{ch340[0][1]}）")
    elif ch340 and not check:
        say("    找到几个 CH340 串口：" + "、".join(p[0] for p in ch340))
        leader_port = ask("主臂是哪个？", ch340[0][0], yes=yes)
    else:
        leader_port = ch340[0][0] if ch340 else "COM3"
        if not ch340:
            say("    主臂（CH340 串口）：没检测到。只用拖动示教可以不接主臂；要主从遥操作，插上后重新运行 setup.cmd。"
                + (f" 现有串口：{'、'.join(p[0] for p in ports)}" if ports else ""))

    step(4, "相机")
    cameras = usb_cameras(ffmpeg) if ffmpeg else []
    for number, camera in enumerate(cameras, 1):
        say(f"    {number}. {camera['name']}  {camera['id']}")
    wrist = overhead = "未检测到：插上相机后重新运行 setup.cmd"
    wrist_rotation = 180
    if len(cameras) < 2:
        say("    要两台 USB 相机（腕部、俯视），现在" + (f"只有 {len(cameras)} 台。" if cameras else "一台也没有。"))
        problems.append("相机不够两台：插好腕部和俯视相机后重新运行 setup.cmd。")
    elif check:
        say("    （只检查：不打开相机，不分腕部和俯视）")
    else:
        sheet = STATE_DIR / "setup-cameras.jpg"
        shown = camera_sheet(cameras, sheet)
        say(f"    {'已打开' if shown else '没能生成'}各相机的画面：{sheet}")
        numbers = [str(n) for n in range(1, len(cameras) + 1)]
        # No default: the number depends on the USB ports, and Enter all the way through would swap the two cameras.
        wrist_no = ask_number("腕部相机（装在夹爪上的）是几号？", numbers, yes=yes)
        if wrist_no is None:
            wrist = overhead = "还没选：重新运行 setup.cmd"
            problems.append("还没选哪台是腕部相机：双击 setup.cmd，看着画面选。")
        else:
            others = [n for n in numbers if n != wrist_no]
            overhead_no = ask_number("俯视相机是几号？", others, others[0], yes=yes)
            wrist, overhead = cameras[int(wrist_no) - 1]["id"], cameras[int(overhead_no) - 1]["id"]
            wrist_rotation = 180 if ask_yes("腕部画面是上下颠倒的吗？（B601 标准装法是倒的）", yes=yes) else 0

    step(5, "机械臂标定")
    follower_ids, leader_ids = calibrations("robots", FOLLOWER_TYPE), calibrations("teleoperators", LEADER_TYPE)
    say(f"    标定目录：{calibration_dir()}")
    follower_id = follower_ids[0] if len(follower_ids) == 1 else "follower1"
    leader_id = leader_ids[0] if len(leader_ids) == 1 else "rebot_arm_102_leader"
    if len(follower_ids) > 1 and not check:
        follower_id = ask(f"从臂有几份标定（{'、'.join(follower_ids)}），用哪份？", follower_ids[0], yes=yes)
    if len(leader_ids) > 1 and not check:
        leader_id = ask(f"主臂有几份标定（{'、'.join(leader_ids)}），用哪份？", leader_ids[0], yes=yes)
    say(f"    从臂：{follower_id if follower_ids else '没有标定文件'}；主臂：{leader_id if leader_ids else '没有标定文件'}")
    if not follower_ids:
        problems.append("从臂还没标定。按 Seeed 官方说明标定一次，参考命令：\n"
                        f"      lerobot-calibrate --robot.type={FOLLOWER_TYPE} --robot.port=can0@1000000 "
                        f"--robot.id={follower_id}")
    if not leader_ids and ch340:
        problems.append("主臂还没标定（只用拖动示教可以先不管）。参考命令：\n"
                        f"      lerobot-calibrate --teleop.type={LEADER_TYPE} --teleop.port={leader_port} "
                        f"--teleop.id={leader_id}")

    step(6, "数据目录和任务")
    old = previous_rig()
    where = "录像放在哪个文件夹？" if old else "录像放在哪个文件夹？（以前录过的，填原来那个文件夹）"
    data_root = Path(ask(where, str(old.get("data_root") or DEFAULT_DATA), yes=yes or check))
    tasks = available_tasks()
    default_task = "tissue-pick" if "tissue-pick" in tasks else (tasks[0] if tasks else "")
    if old.get("default_task") in tasks:
        default_task = old["default_task"]
    if len(tasks) > 1 and not check:           # a task folder copied in from an older install can be picked here
        say(f"    tasks 文件夹里有：{'、'.join(tasks)}")
        picked = ask("默认用哪个任务？", default_task, yes=yes)
        if picked in tasks:
            default_task = picked
        else:
            say(f"    没有「{picked}」这个任务，还是用「{default_task}」。")
    stay = "先用示例任务「纸巾抓放」练手" if default_task == "tissue-pick" and not old else f"用「{default_task}」"
    if not check and ask_yes(f"现在新建一个你自己的任务吗？（选 n 就{stay}）", default=False, yes=yes):
        from new_task import create
        name = ask("任务名（英文小写加短横线，也是文件夹名，例如 cable-routing）：", yes=yes)
        title = ask("中文标题（网页上显示）：", yes=yes)
        instruction = ask("给模型的任务文本（一句英文，采集、训练、推理都用它）：", yes=yes)
        try:
            say(f"    已生成 {create(name, title, instruction, tasks_dir=TASKS_DIR)}")
            default_task = name
        except ConfigError as exc:
            say(f"    没有生成：{exc}（之后可以用 python platform/new_task.py 再建）")
    say(f"    默认任务：{default_task}；录像放 {data_root / default_task / 'recordings'}")

    step(7, "写本机配置")
    text = rig_text(python=sys.executable, runtime=runtime, leader_port=leader_port, follower_id=follower_id,
                    leader_id=leader_id, wrist=wrist, overhead=overhead, wrist_rotation=wrist_rotation,
                    default_task=default_task, data_root=data_root)
    text = with_previous(text, old)
    if check:
        say(f"    （只检查）会写 {LOCAL_RIG}、{PYTHON_FILE}，并在桌面放「B601 采集平台」图标。")
    else:
        if LOCAL_RIG.is_file():
            backup = STATE_DIR / "backup" / f"local-{datetime.now():%Y%m%d-%H%M%S}.yaml"
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(LOCAL_RIG, backup)
            say(f"    旧的 rig/local.yaml 备份到 {backup}")
        LOCAL_RIG.write_text(text, encoding="utf-8")
        PYTHON_FILE.parent.mkdir(parents=True, exist_ok=True)
        PYTHON_FILE.write_text(sys.executable + "\n", encoding="utf-8")
        data_root.mkdir(parents=True, exist_ok=True)
        say(f"    已写 {LOCAL_RIG}")
        say(f"    已写 {PYTHON_FILE}（启动脚本用它找 Python）")
        if ask_yes("在桌面放「B601 采集平台」图标？", yes=yes):
            say("    已放好。" if make_shortcuts() else "    没放成：可以直接双击 platform\\episode-viewer.cmd。")

    say("\n" + ("还要处理：" if problems else "都好了。"))
    for problem in problems:
        say(f"  - {problem}")
    say("\n接下来：")
    say("  1. 不上力自检：在平台文件夹运行 platform\\rebot-follow.cmd --check（只读两臂和两路相机，从臂不上力）。")
    say("  2. 双击桌面「B601 采集平台」打开现场采集页，选拖动示教，开始采。")
    say("  3. 手机：在现场采集页点右上角「手机」，用手机扫弹出的二维码。")
    say("  4. 新任务的完整做法见 README「新建一个任务」。")
    return 1 if problems and check else 0


if __name__ == "__main__":
    raise SystemExit(main())
