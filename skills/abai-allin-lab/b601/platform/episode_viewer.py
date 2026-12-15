"""Local browser for finalized reBot episodes and interrupted captures."""

import argparse
import csv
import json
import math
import os
import re
import socket
import subprocess
import sys
import threading
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from html import escape
from http.server import BaseHTTPRequestHandler

import av
import pyarrow.parquet as pq
from b601_camera_tuner import CameraTuner
from b601_capture_web import CaptureWeb
from b601_task import current_rig, current_task
from b601_view_alignment import REFERENCE


HERE = Path(__file__).resolve().parent
TASK = current_task()
# The selected task's data (task.yaml capture.data_root); --data-root / --corrections-root override.
ROOTS = {"recordings": TASK.recordings_dir.resolve(), "training": TASK.training_dir.resolve(),
         "corrections": TASK.corrections_dir.resolve()}
APP_ID = "b601-library-v2"
PAGES = {"/": "episode-viewer.html", "/capture": "capture-web.html", "/live": "capture-web.html",
         "/camera": "camera-tuner.html"}
CAPTURE_FPS = 25
CAMERAS = {name: f"observation.images.{name}" for name in ("overhead", "wrist")}
JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_yaw", "wrist_roll", "gripper")
TRACE_FIELDS = {
    "target": "sent_motor_deg",
    "leader": "leader_used_deg",
    "velocity": "follower_deg_s",
    "torque": "follower_torque_nm",
}


def local_file(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise FileNotFoundError(relative)
    return path


def dataset_root(group, name):
    parent = ROOTS.get(group)
    if parent is None or not name or Path(name).name != name:
        raise FileNotFoundError("数据集不存在")
    root = (parent / name).resolve()
    if root.parent != parent or not root.is_dir():
        raise FileNotFoundError("数据集不存在")
    return root


def load_info(root):
    return json.loads(local_file(root, "meta/info.json").read_text(encoding="utf-8"))


def read_json(root, relative):
    try:
        data = json.loads(local_file(root, relative).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def fault_reports(root, suffix):
    reports = {}
    for directory in root.glob(f"telemetry-episode-*-{suffix}"):
        match = re.fullmatch(r"telemetry-episode-(\d{6})-" + suffix, directory.name)
        if match and (report := read_json(root, directory.name + "/fault.json")):
            reports[int(match[1])] = report
    return reports


def interrupted_reports(root):
    return fault_reports(root, "interrupted")


def mark_current_training(batches):
    for batch in batches:
        if batch["group"] != "training":
            continue
        report = read_json(ROOTS["training"] / batch["name"], "prepare-report.json") or {}
        clips = report.get("output_episodes")
        if not isinstance(clips, list) or len(clips) != batch["episodes"] or report.get("total_frames") != batch["frames"]:
            continue
        try:
            origins = {(clip["recording"], clip["original_episode"]) for clip in clips}
            ordered = [clip["episode"] for clip in clips] == list(range(1, len(clips) + 1))
        except (KeyError, TypeError):
            continue
        if not ordered or len(origins) != len(clips):
            continue
        batch["currentTraining"] = True
        for raw in batches:
            if raw["group"] == "recordings":
                raw["trainable"] = [index for index in range(raw["episodes"]) if (raw["name"], index + 1) in origins]
        return


def catalog():
    batches = []
    for group, parent in ROOTS.items():
        if not parent.is_dir():
            continue
        recent = []
        for child in parent.iterdir():
            if child.name.startswith("."):
                continue
            try:
                root = dataset_root(group, child.name)
                info = read_json(root, "meta/info.json") or {}
                saved = (info.get("total_episodes", 0) if info.get("codebase_version") == "v3.0"
                         and set(CAMERAS.values()) <= set(info.get("features", {})) else 0)
                interruptions = sorted(interrupted_reports(root)) if group == "recordings" else []
                return_faults = sorted(i for i in fault_reports(root, "return-fault") if i < saved) if group == "recordings" else []
                if saved or interruptions:
                    modified = (root / "meta/info.json").stat().st_mtime_ns if saved else root.stat().st_mtime_ns
                    recent.append((modified, {
                        "group": group, "name": root.name, "episodes": saved, "interruptions": interruptions,
                        "returnFaults": return_faults,
                        "frames": info.get("total_frames", 0), "fps": info.get("fps", CAPTURE_FPS),
                    }))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        batches.extend(batch for _, batch in sorted(recent, key=lambda entry: entry[0], reverse=True))
    mark_current_training(batches)
    return batches


def episode_metadata(root, index):
    # Metadata is split across Parquet files in v3. Locate this episode by its index.
    for file in sorted((root / "meta/episodes").rglob("*.parquet")):
        rows = pq.read_table(local_file(root, file.relative_to(root)),
                             filters=[("episode_index", "=", index)]).to_pylist()
        if rows:
            return rows[0]
    raise FileNotFoundError("这一条的元数据还未保存")


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def joint_values(rows, info, key):
    names = info["features"][key].get("names")
    indices = [names.index(f"{joint}.pos") for joint in JOINTS] if names else range(len(JOINTS))
    return [[number(row[key][index]) for index in indices] for row in rows]


def trace_rows(root, index, length):
    try:
        journal = root / f"telemetry-episode-{index:06d}.jsonl"
        if journal.is_file():
            rows = []
            with local_file(root, journal.name).open(encoding="utf-8") as file:
                for line in file:
                    item = json.loads(line)
                    row = {"frame_index": item["frame_index"], "cycle_s": item["seconds"],
                           "unix_time_ns": item["unix_time_ns"],
                           "overhead_valid": "1" if item["camera_valid"]["overhead"] else "0"}
                    for source, column in (("target_motor_deg", "sent_motor_deg"),
                                           ("follower_velocity_deg_s", "follower_deg_s"),
                                           ("follower_torque_nm", "follower_torque_nm")):
                        for j, value in enumerate(item.get(source) or (), 1):
                            row[f"J{j}_{column}"] = value
                    rows.append(row)
            if len(rows) == length and all(row["frame_index"] == i for i, row in enumerate(rows)):
                return rows, "aligned"
            return [], "mismatch"
        path = local_file(root, f"telemetry-episode-{index:06d}.csv")
        with path.open(encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file))
        if len(rows) == length and all(int(row["frame_index"]) == i for i, row in enumerate(rows)):
            return rows, "aligned"
    except FileNotFoundError:
        return [], "missing"
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        pass
    return [], "mismatch"


def increasing(values):
    return bool(values) and all(v is not None for v in values) and all(a < b for a, b in zip(values, values[1:]))


def wall_ms(row):
    try:
        return int(row["unix_time_ns"]) // 1_000_000
    except (KeyError, ValueError, TypeError):
        return None


def telemetry_series(rows, fields):
    series = {}
    for label, field in fields.items():
        keys = [f"J{i}_{field}" for i in range(1, len(JOINTS) + 1)]
        if rows and all(key in rows[0] for key in keys):
            series[label] = [[number(row.get(key)) for key in keys] for row in rows]
    return series


def fault_details(report, trace, time, fps):
    failure = report.get("failure") or {}
    request = report.get("motor_position_request") or {}
    messages = [entry["message"] for entry in report.get("exceptions", []) if entry.get("message")]
    joint = request.get("joint") or failure.get("joint")
    if not joint and failure.get("stage") == "return_to_start":
        for message in messages:
            if match := re.match(r"^(J[1-7]) 实际位置 ", message):
                joint = match[1]
                break
    detected = failure.get("detected_unix_ns")
    frame = failure.get("frame_index")
    first = wall_ms(trace[0]) if trace else None
    point, basis = (time[-1], "最后留存帧") if time else (None, "无时间记录")
    if first is not None and isinstance(detected, int):
        point, basis = max(0.0, (detected - int(trace[0]["unix_time_ns"])) / 1e9), "日志时间"
    elif isinstance(frame, int):
        point, basis = (time[frame] if 0 <= frame < len(time) else frame / fps), "按帧定位"
    drive = {joint: status for joint, status in (report.get("cached_drive_fault_reports") or {}).items()
             if status.get("fault_raw") or status.get("warning_raw")}
    return {
        "time": point, "timeBasis": basis, "localTime": failure.get("local_time"),
        "frameIndex": frame, "stage": failure.get("stage"),
        "messages": messages, "joint": joint, "request": request, "drive": drive, "note": report.get("note"),
        "disableAcknowledged": (report.get("latest_disable_attempt") or {}).get("all_acknowledged"),
        "videoError": report.get("video_archive_error"),
    }


def interruption_video(root, index, camera):
    if camera not in CAMERAS:
        raise FileNotFoundError("相机不存在")
    directory = root / f"telemetry-episode-{index:06d}-interrupted"
    path = local_file(root, directory / f"{camera}.mp4")
    if path.parent != directory:
        raise FileNotFoundError("视频不存在")
    return path


def interrupted_payload(group, name, index):
    if group != "recordings":
        raise FileNotFoundError("找不到中断录制")
    root = dataset_root(group, name)
    report = interrupted_reports(root).get(index)
    if not report:
        raise FileNotFoundError("找不到中断录制")
    prefix = f"telemetry-episode-{index:06d}"
    trace = []
    for relative in (f"{prefix}-interrupted/telemetry.csv", f"{prefix}.partial.csv"):
        try:
            with local_file(root, relative).open(encoding="utf-8", newline="") as file:
                for row in csv.DictReader(file):
                    if row.get("frame_index") != str(len(trace)) or None in row.values():
                        break
                    trace.append(row)
        except FileNotFoundError:
            continue
        break

    fps = (read_json(root, "meta/info.json") or {}).get("fps") or CAPTURE_FPS
    videos, video_counts = {}, {}
    dropped = report.get("encoder_dropped_frames") or {}
    for camera, feature in CAMERAS.items():
        try:
            path = interruption_video(root, index, camera)
            with av.open(str(path)) as container:
                video = container.streams.video[0]
                duration = float(video.duration * video.time_base) if video.duration is not None else 0
                if not duration or not video.frames:
                    continue
                video_counts[camera] = video.frames
                videos[camera] = {
                    "src": "/media?" + urlencode({"group": group, "batch": name, "interrupted": index, "camera": camera}),
                    "start": 0, "end": duration,
                    "sync": video.average_rate == fps and video.start_time == 0 and not dropped.get(feature),
                }
        except (OSError, av.error.FFmpegError, IndexError):
            continue
    count = len(trace) or max(video_counts.values(), default=0)
    for camera, track in videos.items():
        track["sync"] = track["sync"] and video_counts[camera] >= count
        if track["sync"]:
            track["end"] = min(track["end"], count / fps)
    video_time = [frame / fps for frame in range(count)]
    elapsed = [number(row.get("cycle_s")) for row in trace]
    has_capture_time = increasing(elapsed)
    time = [t - elapsed[0] for t in elapsed] if has_capture_time else video_time
    series = telemetry_series(trace, {"position": "follower_deg", **TRACE_FIELDS})
    series.setdefault("position", [[None] * len(JOINTS) for _ in range(count)])
    return {
        "index": index, "interrupted": True, "task": "", "count": count, "fps": fps,
        "time": time, "videoTime": video_time, "timeBasis": "capture" if has_capture_time else "video",
        "traceStatus": "aligned" if trace else "missing", "series": series,
        "wallMs": [wall_ms(row) for row in trace],
        "overheadValid": [{"0": False, "1": True}.get(row.get("overhead_valid")) for row in trace],
        "videos": videos, "fault": fault_details(report, trace, time, fps),
    }


def episode_payload(group, name, index):
    root = dataset_root(group, name)
    info = load_info(root)
    if info.get("codebase_version") != "v3.0" or not 0 <= index < info["total_episodes"]:
        raise FileNotFoundError("找不到已保存的这条录制")
    meta = episode_metadata(root, index)
    path = info["data_path"].format(chunk_index=meta["data/chunk_index"], file_index=meta["data/file_index"])
    rows = pq.read_table(local_file(root, path),
                         columns=["frame_index", "timestamp", "observation.state", "action"],
                         filters=[("episode_index", "=", index)]).sort_by("frame_index").to_pylist()
    length = meta["length"]
    if len(rows) != length or length < 1 or any(row["frame_index"] != i for i, row in enumerate(rows)):
        raise ValueError("状态和动作的帧号还未对齐，等录制保存后再刷新")

    video_time = [number(row["timestamp"]) for row in rows]
    if not increasing(video_time):
        raise ValueError("视频时间戳无效")
    trace, trace_status = trace_rows(root, index, length)
    elapsed = [number(row.get("cycle_s")) for row in trace]
    has_capture_time = increasing(elapsed)
    origin = elapsed[0] if has_capture_time else video_time[0]
    time = [t - origin for t in (elapsed if has_capture_time else video_time)]
    series = {"position": joint_values(rows, info, "observation.state")}
    series.update(telemetry_series(trace, TRACE_FIELDS))
    if "target" not in series:
        series["action"] = joint_values(rows, info, "action")

    videos = {}
    for name_key, feature in CAMERAS.items():
        prefix = f"videos/{feature}/"
        if meta.get(prefix + "file_index") is None:
            continue
        path = info["video_path"].format(video_key=feature, chunk_index=meta[prefix + "chunk_index"],
                                         file_index=meta[prefix + "file_index"])
        try:
            media = local_file(root, path).relative_to(root / "videos")
        except (FileNotFoundError, ValueError):
            continue
        videos[name_key] = {
            "src": "/media?" + urlencode({"group": group, "batch": name, "file": media.as_posix()}),
            "start": meta[prefix + "from_timestamp"],
            "end": meta[prefix + "to_timestamp"],
        }

    return_fault = (read_json(root, f"telemetry-episode-{index:06d}-return-fault/fault.json")
                    if group == "recordings" else None)
    return {
        "index": index,
        "task": " / ".join(meta.get("tasks") or []),
        "count": length,
        "fps": info["fps"],
        "time": time,
        "videoTime": video_time,
        "timeBasis": "capture" if has_capture_time else "video",
        "traceStatus": trace_status,
        "series": series,
        "wallMs": [wall_ms(row) for row in trace],
        "overheadValid": [{"0": False, "1": True}.get(row.get("overhead_valid")) for row in trace],
        "videos": videos,
        "fault": fault_details(return_fault, trace, time, info["fps"]) if return_fault else None,
    }


def byte_range(header, size):
    if header is None:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not match or not any(match.groups()):
        raise ValueError("invalid range")
    first, last = match.groups()
    if first:
        start = int(first)
        end = min(size - 1, int(last)) if last else size - 1
    else:
        start, end = max(0, size - int(last)), size - 1
    if start >= size or end < start:
        raise ValueError("range outside file")
    return start, end


def page(name):
    """An HTML page with the task title filled in ({{TASK_TITLE}})."""
    text = (HERE / name).read_text(encoding="utf-8")
    return text.replace("{{TASK_TITLE}}", escape(TASK.title)).encode("utf-8")


def task_summary():
    ref_image, ref_marks = TASK.view_reference_files
    has = lambda path: bool(path and path.is_file())
    return {"name": TASK.name, "title": TASK.title, "instruction": TASK.instruction,
            "modes": list(TASK.capture.modes), "defaultMode": TASK.capture.default_mode,
            "dataRoot": str(TASK.data_root),
            "files": {"startPose": has(TASK.start_pose_file), "cameraControls": has(TASK.camera_controls_file),
                      "brightnessTargets": has(TASK.brightness_targets_file),
                      "viewReference": has(ref_image) and has(ref_marks)}}


MAX_BODY = 2048             # bytes of JSON a page button may send
MAX_DRAIN = 64 * 1024       # bytes read (and thrown away) of a longer one before refusing it
BODY_TIMEOUT_S = 5.0


class ViewerHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.serve()

    def do_HEAD(self):
        self.serve()

    def read_body(self):
        """The request's body; None when there is none or it is longer than MAX_BODY.

        Called before any answer, refusals included: closing a connection with unread data makes Windows reset it,
        and the page then sometimes gets a network error instead of the answer."""
        try:
            length=int(self.headers.get("Content-Length","0"))
        except ValueError:
            return None
        if length<=0:
            return None
        usual=self.connection.gettimeout()
        self.connection.settimeout(BODY_TIMEOUT_S)   # a sender that stops half-way does not hold the thread
        try:
            body=self.rfile.read(min(length,MAX_DRAIN))
        finally:
            self.connection.settimeout(usual)
        return body if length<=MAX_BODY else None

    def do_POST(self):
        body=self.read_body()
        host=self.headers.get("Host")
        if (host not in self.server.hosts
                or self.headers.get("Origin")!=f"http://{host}"
                or self.headers.get("X-B601-Token")!=self.server.capture.token):
            self.send_json({"error":"只接受本机采集网页的输入"},403)
            return
        try:
            if self.headers.get_content_type()!="application/json" or body is None:
                raise ValueError("需要 JSON 输入")
            data=json.loads(body)
            if not isinstance(data,dict):
                raise ValueError("输入格式不正确")
            result=None
            if self.path=="/api/capture/input":
                self.server.capture.input(data)
            elif self.path=="/api/capture/start":
                self.server.capture.console.start(str(data.get("program","teach")))
            elif self.path=="/api/camera/set":
                result=self.server.tuner.set(data.get("role"),data.get("key"),data.get("value"),bool(data.get("auto")))
            elif self.path=="/api/camera/save":
                result=self.server.tuner.save(data.get("role"))
            elif self.path=="/api/camera/revert":
                result=self.server.tuner.revert(data.get("role"))
            elif self.path=="/api/camera/note":
                result=self.server.tuner.set_note(data.get("text"),data.get("level","info"))
            elif self.path=="/api/phone":
                if self.server.phone is None:   # a phone opens the page but does not open it further
                    raise ValueError("只能在电脑上打开手机访问")
                result=self.server.phone.open()
            else:
                self.send_json({"error":"接口不存在"},404)
                return
            self.send_json({"ok":True,"result":result})
        except (ValueError,TypeError,OSError,RuntimeError,subprocess.SubprocessError) as exc:
            self.send_json({"error":str(exc)},409)

    def serve(self):
        # Literal addresses only (this listener's own), so another site that resolves to this PC is refused.
        if self.headers.get("Host") not in self.server.hosts:
            self.send_error(403)
            return
        url = urlsplit(self.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        try:
            if url.path in PAGES:
                self.respond(page(PAGES[url.path]), "text/html; charset=utf-8")
            elif url.path in ("/record-library.css", "/capture-web.js", "/capture-web.css"):
                content_type = "text/javascript" if url.path.endswith(".js") else "text/css"
                self.respond((HERE / url.path[1:]).read_bytes(), content_type + "; charset=utf-8")
            elif url.path=="/api/task":
                self.send_json(task_summary())
            elif url.path=="/api/camera/state":
                roi=[float(v) for v in query["roi"].split(",")] if query.get("roi") else None
                if roi is not None and (len(roi)!=4 or not all(0<=v<=1 for v in roi)):
                    raise ValueError("对焦区域格式不对")
                self.send_json(dict(self.server.tuner.state(query.get("role","overhead"),roi),
                                    token=self.server.capture.token))
            elif url.path.startswith("/camera-stream/"):
                self.server.tuner.stream(self,url.path[len("/camera-stream/"):])
            elif url.path=="/api/capture/status":
                self.send_json(self.server.capture.status())
            elif url.path=="/api/workbench":
                self.send_json({"app":APP_ID,"task":TASK.name})
            elif url.path=="/phone-qr.png":
                png=self.server.phone.qr() if self.server.phone is not None else None
                if png is None:
                    raise FileNotFoundError("二维码")
                self.respond(png,"image/png")
            elif url.path=="/capture/reference.jpg":
                if REFERENCE is None or not REFERENCE.is_file():
                    raise FileNotFoundError("机位参考图")
                self.respond(REFERENCE.read_bytes(),"image/jpeg")
            elif url.path.startswith("/stream/"):
                self.server.capture.stream(self,url.path[8:])
            elif url.path == "/api/batches":
                self.send_json(catalog())
            elif url.path == "/api/episode":
                payload = interrupted_payload if query.get("interrupted") == "1" else episode_payload
                self.send_json(payload(query["group"], query["batch"], int(query["index"])))
            elif url.path == "/media":
                root = dataset_root(query["group"], query["batch"])
                if "interrupted" in query:
                    if query["group"] != "recordings":
                        raise FileNotFoundError("视频不存在")
                    path = interruption_video(root, int(query["interrupted"]), query["camera"])
                else:
                    path = local_file(root, Path("videos") / query["file"])
                    if not path.is_relative_to(root / "videos") or path.suffix.lower() != ".mp4":
                        raise FileNotFoundError("视频不存在")
                self.send_video(path)
            else:
                self.send_error(404)
        except ConnectionError:
            pass
        except FileNotFoundError:
            self.send_json({"error": "录制或视频未找到。录制保存后可以刷新列表。"}, 404)
        except Exception as exc:
            self.send_json({"error": str(exc)}, 400)

    def respond(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, body, status=200):
        self.respond(json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                     "application/json; charset=utf-8", status)

    def send_video(self, path):
        with path.open("rb") as file:
            size = path.stat().st_size
            header = self.headers.get("Range")
            try:
                start, end = byte_range(header, size)
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            remaining = end - start + 1
            self.send_response(206 if header else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(remaining))
            if header:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            file.seek(start)
            while remaining and (block := file.read(min(remaining, 256 * 1024))):
                self.wfile.write(block)
                remaining -= len(block)


def open_viewer(url):
    for variable in ("PROGRAMFILES","PROGRAMFILES(X86)","LOCALAPPDATA"):
        path=Path(os.environ.get(variable,"."))/"Google/Chrome/Application/chrome.exe"
        if path.is_file():
            subprocess.Popen([str(path),url],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            return
    webbrowser.open(url)


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True
    phone = None    # PhoneAccess on the PC's own listener; None on the listeners a phone talks to

    def server_bind(self):
        if os.name == "nt":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # Not HTTPServer.server_bind: it looks up the address's host name, which nothing here uses and which takes
        # about 5 s per address on a network without reverse DNS (the wait after pressing 「手机」).
        TCPServer.server_bind(self)
        address, port = self.server_address[:2]
        self.server_name, self.server_port = address, port
        self.hosts = ({f"127.0.0.1:{port}", f"localhost:{port}"} if address == "127.0.0.1"
                      else {f"{address}:{port}"})


class PhoneAccess:
    """「手机」 on the 现场采集 page: the same page, also on this PC's network addresses (same port), plus a QR code.

    Opened on the first press, kept until the page's window closes. The page answers the phone exactly as it
    answers the PC (no code to type). The Windows firewall rule for the port is added on the first press if it
    is missing (one Windows confirmation)."""

    def __init__(self, local):
        self.local = local
        self.listeners = {}     # address -> ViewerServer
        self.lock = threading.Lock()

    def urls(self):
        return [f"http://{address}:{self.local.server_port}/capture" for address in self.listeners]

    def open(self):
        from b601_lan import ensure_firewall, lan_addresses
        with self.lock:
            note = ensure_firewall(self.local.server_port)
            problems = []
            for address in lan_addresses():
                if address in self.listeners:
                    continue
                try:
                    listener = ViewerServer((address, self.local.server_port), ViewerHandler)
                except OSError as exc:
                    problems.append(f"{address}：{exc}")
                    continue
                listener.capture, listener.tuner = self.local.capture, self.local.tuner
                threading.Thread(target=listener.serve_forever, name=f"phone-{address}", daemon=True).start()
                self.listeners[address] = listener
            if not self.listeners:
                raise RuntimeError("这台电脑没连上网络：电脑和手机连同一个 Wi-Fi，或者电脑连手机热点，再点「手机」。"
                                   + (f"（{'；'.join(problems)}）" if problems else ""))
            return {"urls": self.urls(), "note": note}

    def qr(self):
        from b601_lan import qr_png
        urls = self.urls()
        return qr_png(urls[0]) if urls else None

    def close(self):
        for listener in self.listeners.values():
            listener.shutdown()
            listener.server_close()


def main():
    parser = argparse.ArgumentParser(description="reBot 本地录制回放")
    parser.add_argument("--port", type=int, default=int(current_rig().web.port))
    parser.add_argument("--data-root", type=Path,
                        help="Parent of recordings/, training/, corrections/<task>/ (default: the task's data_root)")
    parser.add_argument("--corrections-root", type=Path, help="Optional directory of individual sessions")
    parser.add_argument("--page", choices=("library","capture"), default="library")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if args.data_root:
        for group in ("recordings", "training"):
            ROOTS[group] = (args.data_root / group).resolve()
        ROOTS["corrections"] = (args.data_root / "corrections" / TASK.name).resolve()
    if args.corrections_root:
        ROOTS["corrections"] = args.corrections_root.resolve()
    page="capture" if args.page=="capture" else ""
    try:
        httpd=ViewerServer(("127.0.0.1", args.port), ViewerHandler)
    except OSError:
        from urllib.request import urlopen
        base=f"http://127.0.0.1:{args.port}"
        try:
            with urlopen(base+"/api/workbench",timeout=2) as response:
                running=json.load(response)
        except (OSError, ValueError):
            running={}
        if running.get("app")!=APP_ID:
            raise SystemExit(f"端口 {args.port} 已被别的程序占用（可能是旧版采集网页），请先关掉它的窗口再启动。")
        if running.get("task")!=TASK.name:
            raise SystemExit(f"端口 {args.port} 上的采集网页在用任务「{running.get('task')}」，"
                             f"不是「{TASK.name}」。请先关掉那个网页窗口再启动。")
        if not args.no_browser:
            open_viewer(base+"/"+page)
        return
    with httpd as server:
        server.capture=CaptureWeb()
        server.tuner=CameraTuner()
        server.phone=PhoneAccess(server)
        url = f"http://127.0.0.1:{server.server_port}/{page}"
        print(f"reBot 录制回放 · 任务：{TASK.title}（{TASK.name}）  {url}\n"
              f"录像目录：{ROOTS['recordings']}\n关闭此窗口或按 Ctrl+C 停止。", flush=True)
        if not args.no_browser:
            open_viewer(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.phone.close()
            server.tuner.close()
            server.capture.feed.close()


if __name__ == "__main__":
    main()
