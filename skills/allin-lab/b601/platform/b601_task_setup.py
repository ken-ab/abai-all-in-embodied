"""Make a task's reference files from a recorded batch (offline) or from the arm.

All output goes into the selected task's directory (B601_TASK, else the rig's default_task). A file
that already exists is first copied to state/<task>/backup/.

    python b601_task_setup.py grid           --from-recording <batch> [--episode 0] [--frame 0]
        Save the overhead and wrist frames with a pixel grid (state/<task>/grid-*.jpg) to read box
        coordinates off for the two commands below.
    python b601_task_setup.py start-pose     --from-recording <batch> [--episode 0] [--frame 0]
    python b601_task_setup.py start-pose     --from-arm
        start-pose.json: the measured follower angles of that frame / of the arm now (torque stays off).
    python b601_task_setup.py view-reference --from-recording <batch> [--episode 0] [--frame 0]
                                             --box 名字 x0 y0 x1 y1 [--box ...]
        overhead-reference.jpg + overhead-landmarks.json: 1-2 boxes around things that never move
        (a logo on the mat, a taped corner). The first box should be unique in the picture.
    python b601_task_setup.py brightness-targets --from-recording <batch> [<batch> ...] [--frames 5]
                                             (--region 角色 名字 x0 y0 x1 y1 ... | --regions-from <json>)
        camera-brightness.json: mean grey level of fixed regions (table, wall, mat; not where parts or
        the arm will be) over the first frames of every episode, median over the batches, plus
        --offset (0.8: the video encoding makes pictures ~0.5-1.2 levels darker than the camera's).

<batch> is a directory, or a batch name under the task's recordings directory. Boxes are in the
native 640x480 picture, x0 y0 x1 y1, as the recorder saves it (the wrist picture already turned 180°).
"""

import argparse
from datetime import datetime
import json
from pathlib import Path
import shutil
import sys
import time

import cv2
import numpy as np

from b601_task import ConfigError, current_task

JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_yaw", "wrist_roll", "gripper")
CAMERAS = {"overhead": "observation.images.overhead", "wrist": "observation.images.wrist"}
FRAME = (640, 480)


# ---------------------------------------------------------------- reading a recorded batch
def batch_dir(value, task):
    path = Path(value)
    if not path.is_dir():
        path = task.recordings_dir / value
    if not (path / "meta" / "info.json").is_file():
        raise ConfigError(f"{value} 不是已保存的录像批次（找不到 meta/info.json）。")
    return path


def episode_meta(root, index):
    import pyarrow.parquet as pq
    for file in sorted((root / "meta" / "episodes").rglob("*.parquet")):
        rows = pq.read_table(file, filters=[("episode_index", "=", index)]).to_pylist()
        if rows:
            return rows[0]
    raise ConfigError(f"{root.name} 里没有第 {index} 条（从 0 数）。")


def episode_count(root):
    return int(json.loads((root / "meta" / "info.json").read_text(encoding="utf-8"))["total_episodes"])


def state_row(root, index, frame):
    import pyarrow.parquet as pq
    info = json.loads((root / "meta" / "info.json").read_text(encoding="utf-8"))
    meta = episode_meta(root, index)
    path = root / info["data_path"].format(chunk_index=meta["data/chunk_index"], file_index=meta["data/file_index"])
    rows = pq.read_table(path, columns=["frame_index", "observation.state"],
                         filters=[("episode_index", "=", index), ("frame_index", "=", frame)]).to_pylist()
    if not rows:
        raise ConfigError(f"{root.name} 第 {index} 条没有第 {frame} 帧。")
    names = info["features"]["observation.state"].get("names") or [f"{j}.pos" for j in JOINTS]
    values = rows[0]["observation.state"]
    return {joint: round(float(values[names.index(f"{joint}.pos")]), 3) for joint in JOINTS}


def video_frames(root, index, role, frames):
    """RGB frames (native size) of one episode's camera, by frame index within the episode."""
    import av
    info = json.loads((root / "meta" / "info.json").read_text(encoding="utf-8"))
    meta = episode_meta(root, index)
    feature = CAMERAS[role]
    prefix = f"videos/{feature}/"
    if meta.get(prefix + "file_index") is None:
        raise ConfigError(f"{root.name} 第 {index} 条没有{role}视频。")
    path = root / info["video_path"].format(video_key=feature, chunk_index=meta[prefix + "chunk_index"],
                                            file_index=meta[prefix + "file_index"])
    fps = float(info["fps"])
    start = float(meta[prefix + "from_timestamp"])
    wanted = sorted(set(int(f) for f in frames))
    out = {}
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        first = start + wanted[0] / fps
        container.seek(max(0, int((first - 1.0) / stream.time_base)), stream=stream, backward=True)
        for frame in container.decode(stream):
            t = float(frame.pts * stream.time_base)
            k = round((t - start) * fps)
            if k in wanted and k not in out:
                out[k] = frame.to_ndarray(format="rgb24")
            if k > wanted[-1]:
                break
    missing = [k for k in wanted if k not in out]
    if missing:
        raise ConfigError(f"{root.name} 第 {index} 条{role}视频里解不出第 {missing} 帧。")
    return [out[k] for k in wanted]


# ---------------------------------------------------------------- writing into the task
def backup(path, task):
    if path.is_file():
        folder = task.state_dir / "backup"
        folder.mkdir(parents=True, exist_ok=True)
        copy = folder / f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S}{path.suffix}"
        shutil.copy2(path, copy)
        print(f"原来的 {path.name} 已备份到 {copy}")


def write_json(path, data, task):
    backup(path, task)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入 {path}")


def check_box(box, what):
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= FRAME[0] and 0 <= y0 < y1 <= FRAME[1]):
        raise ConfigError(f"{what} 的框 {box} 超出 640×480 画面或顺序不对（要 x0<x1、y0<y1）。")
    return [int(v) for v in box]


# ---------------------------------------------------------------- commands
def cmd_grid(args, task):
    root = batch_dir(args.from_recording, task)
    task.state_dir.mkdir(parents=True, exist_ok=True)
    for role in CAMERAS:
        rgb = video_frames(root, args.episode, role, [args.frame])[0]
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        for x in range(0, bgr.shape[1], 20):
            cv2.line(bgr, (x, 0), (x, bgr.shape[0]), (0, 255, 255) if x % 100 == 0 else (90, 90, 90), 1)
        for y in range(0, bgr.shape[0], 20):
            cv2.line(bgr, (0, y), (bgr.shape[1], y), (0, 255, 255) if y % 100 == 0 else (90, 90, 90), 1)
        for x in range(0, bgr.shape[1], 100):
            for y in range(0, bgr.shape[0], 100):
                cv2.putText(bgr, f"{x},{y}", (x + 2, y + 12), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 255, 255), 1)
        out = task.state_dir / f"grid-{role}.jpg"
        out.write_bytes(cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes())  # imwrite fails on non-ASCII paths
        print(f"{role}：{out}（黄线每 100 像素，灰线每 20 像素）")


def cmd_start_pose(args, task):
    if args.from_arm:
        import rebot_follow as rf
        with rf.connect_follower_disabled() as power:
            samples = []
            for _ in range(5):
                samples.append(rf.read_follower(power.follower))
                time.sleep(0.1)
        spread = max(max(s[j] for s in samples) - min(s[j] for s in samples) for j in JOINTS)
        if spread > 0.5:
            raise ConfigError(f"读数在动（最大变化 {spread:.2f}°），请让从臂停稳后再试。")
        pose = {j: round(float(np.median([s[j] for s in samples])), 3) for j in JOINTS}
        source = "从臂断力状态下的实测角度（b601_task_setup.py start-pose --from-arm）"
    else:
        root = batch_dir(args.from_recording, task)
        pose = state_row(root, args.episode, args.frame)
        source = f"录像 {root.name} 第 {args.episode} 条第 {args.frame} 帧的从臂实测角度"
    write_json(task.start_pose_file, {
        "created": datetime.now().isoformat(timespec="seconds"),
        "note": f"{task.title}的从臂起始位（电机角，度）。来源：{source}。{args.note or ''}".strip(),
        "pose_deg": pose,
    }, task)
    print("  " + "  ".join(f"{j} {v:+.2f}" for j, v in pose.items()))


def cmd_view_reference(args, task):
    if not args.box:
        raise ConfigError("至少要一个 --box 名字 x0 y0 x1 y1（先用 grid 命令看坐标）。")
    image_path, marks_path = task.view_reference_files
    if image_path is None or marks_path is None:
        raise ConfigError("任务配置里没有 cameras.view_reference。")
    root = batch_dir(args.from_recording, task)
    rgb = video_frames(root, args.episode, "overhead", [args.frame])[0]
    if (rgb.shape[1], rgb.shape[0]) != FRAME:
        rgb = cv2.resize(rgb, FRAME, interpolation=cv2.INTER_AREA)
    landmarks = [{"name": name, "box": check_box([int(v) for v in box], name)} for name, *box in args.box]
    backup(image_path, task)
    ok, jpeg = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 95])
    image_path.write_bytes(jpeg.tobytes())
    print(f"已写入 {image_path}")
    write_json(marks_path, {
        "created": datetime.now().isoformat(timespec="seconds"),
        "image": image_path.name,
        "note": (f"{task.title}的俯视机位参考：录像 {root.name} 第 {args.episode} 条第 {args.frame} 帧。"
                 f"{args.note or ''}").strip(),
        "camera_controls": task.camera_controls().get("overhead", {}),
        "landmarks": landmarks,
    }, task)
    import b601_view_alignment as view
    if view.REFERENCE != image_path:
        return
    _, marks = view.reference()
    for mark in marks:
        print(f"  {mark['name']}：{'画面里唯一，可单独判断' if mark['unique'] else '不唯一，只在和唯一标志一致时参与判断'}")
    if not any(mark["unique"] for mark in marks):
        print("  注意：没有一个标志是唯一的，被手臂挡住时容易误判。最好换一个有花纹或字的地方。")
    report = view.alignment(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    print(f"  自检（同一帧）：{report['status']}  {report.get('message', '')}")


def cmd_brightness(args, task):
    regions = {"overhead": [], "wrist": []}
    if args.regions_from:
        spec = json.loads(Path(args.regions_from).read_text(encoding="utf-8"))
        for role, items in spec["regions"].items():
            regions[role] = [(r["name"], check_box(r["box"], r["name"])) for r in items]
    for role, name, *box in args.region or []:
        if role not in regions:
            raise ConfigError(f"--region 的角色只能是 overhead 或 wrist，不是 {role}。")
        regions[role].append((name, check_box([int(v) for v in box], name)))
    if not any(regions.values()):
        raise ConfigError("没有区域：用 --region 角色 名字 x0 y0 x1 y1，或 --regions-from 现有的 camera-brightness.json。")
    per_batch = {role: [[] for _ in boxes] for role, boxes in regions.items()}
    names = []
    for value in args.from_recording:
        root = batch_dir(value, task)
        names.append(root.name)
        levels = {role: [[] for _ in boxes] for role, boxes in regions.items()}
        for index in range(episode_count(root)):
            for role, boxes in regions.items():
                if not boxes:
                    continue
                for rgb in video_frames(root, index, role, range(args.frames)):
                    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
                    for i, (_, (x0, y0, x1, y1)) in enumerate(boxes):
                        levels[role][i].append(float(grey[y0:y1, x0:x1].mean()))
        for role, boxes in regions.items():
            for i in range(len(boxes)):
                per_batch[role][i].append(float(np.mean(levels[role][i])))
    out = {role: [{"name": name, "box": box, "level": round(float(np.median(per_batch[role][i])) + args.offset, 1)}
                  for i, (name, box) in enumerate(boxes)] for role, boxes in regions.items() if boxes}
    write_json(task.brightness_targets_file, {
        "note": (f"{task.title}两台相机画面亮度的目标值。来源：{'、'.join(names)} 每条开头 {args.frames} 帧，"
                 f"从臂在起始位。每个区域取各批平均的中位数，再加 {args.offset} 抵消视频编码带来的变暗，"
                 "所以是相机原始画面上的值。区域要选在不会被零件和手臂挡住的地方；判断时取各区域「现在/目标」比值的中位数。"
                 f"{args.note or ''}").strip(),
        "frame": list(FRAME),
        "regions": out,
    }, task)
    for role, items in out.items():
        print(f"  {role}：" + "，".join(f"{r['name']} {r['level']}" for r in items))
    print("  当前校准值（state/）不受影响；下一条开录前会按新目标重新校准。")


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def frame_args(p):
        p.add_argument("--from-recording", required=True, help="录像批次目录，或任务录像目录下的批次名")
        p.add_argument("--episode", type=int, default=0, help="第几条，从 0 数")
        p.add_argument("--frame", type=int, default=0, help="第几帧，从 0 数")

    frame_args(sub.add_parser("grid", help="导出带坐标网格的画面，用来读框的坐标"))
    p = sub.add_parser("start-pose", help="生成 start-pose.json")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-recording", help="录像批次目录或批次名")
    source.add_argument("--from-arm", action="store_true", help="连接从臂（不上力）读当前姿态")
    p.add_argument("--episode", type=int, default=0)
    p.add_argument("--frame", type=int, default=0)
    p.add_argument("--note", help="补充说明，写进文件")
    p = sub.add_parser("view-reference", help="生成俯视机位参考")
    frame_args(p)
    p.add_argument("--box", nargs=5, action="append", metavar=("名字", "x0", "y0", "x1", "y1"))
    p.add_argument("--note")
    p = sub.add_parser("brightness-targets", help="生成亮度目标")
    p.add_argument("--from-recording", nargs="+", required=True, help="一个或几个录像批次")
    p.add_argument("--frames", type=int, default=5, help="每条取开头几帧（从臂在起始位）")
    p.add_argument("--region", nargs=6, action="append", metavar=("角色", "名字", "x0", "y0", "x1", "y1"))
    p.add_argument("--regions-from", help="沿用某个 camera-brightness.json 里的区域")
    p.add_argument("--offset", type=float, default=0.8)
    p.add_argument("--note")
    args = parser.parse_args(argv)
    try:
        task = current_task()
        print(f"任务：{task.title}（{task.name}）  {task.dir}")
        {"grid": cmd_grid, "start-pose": cmd_start_pose, "view-reference": cmd_view_reference,
         "brightness-targets": cmd_brightness}[args.command](args, task)
    except ConfigError as exc:
        print(f"没有完成：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
