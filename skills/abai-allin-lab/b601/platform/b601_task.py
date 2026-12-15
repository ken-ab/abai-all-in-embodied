"""Task and rig configuration for the B601 platform.

    rig/local.yaml            this PC (written by setup.cmd, git-ignored): leader port, camera USB IDs,
                              runtime paths, where recordings go. Shared by every task.
    tasks/<name>/task.yaml    one task: instruction, prompts, start pose, camera files, gripper, inference

Which rig file: the environment variable B601_RIG, else rig/local.yaml.
Which task: the environment variable B601_TASK (a task name under tasks/, or a path to a task
directory or task.yaml), otherwise the rig's default_task. Anything a task.yaml leaves out falls back
to TASK_DEFAULTS below, i.e. the platform's own behaviour, so a new task only states what differs.

Where a task's recordings go is a property of the PC: the rig's task_data_roots[<task>], else the
task's capture.data_root, else <rig data_root>/<task>.

Relative paths in a task.yaml are relative to the task directory. Runtime state that changes on every
run (the current brightness calibration) lives in <repo>/state/<task>/, which git ignores.

    python b601_task.py            print the selected task and the files it uses
    python b601_task.py --list     list the tasks
"""

import copy
from functools import lru_cache
import os
from pathlib import Path
import re
import sys

import yaml

PLATFORM = Path(__file__).resolve().parent
REPO = PLATFORM.parent
TASKS_DIR = REPO / "tasks"
STATE_DIR = REPO / "state"
SCHEMA = 1

# Platform behaviour when a task.yaml does not say otherwise. Only task-dependent things are here;
# safety tolerances, return speeds and the like stay constants in the code that uses them.
TASK_DEFAULTS = {
    "capture": {
        "modes": ["teach", "follow"],
        "default_mode": "teach",
        "data_root": None,                      # default: <rig data_root>/<task name>
        "prompts": {
            # Before Enter starts a hand-guided take.
            "prepare": "合上从臂夹爪、摆好零件",
            # Shown once the arm is light; keep it one clause, the platform adds the Q / Esc keys.
            "teach_grip": "夹爪先用手张开，对准零件后按 A，电机限力合拢夹住；放好后按空格张开，抬起夹爪",
        },
    },
    "start_pose": "start-pose.json",            # missing file: the first take of a batch sets it
    "return_path": {"j2_waypoint_deg": 45.0},
    "gripper": {
        "grip_torque_nm": 0.8,
        "teach_label": {"closed_deg": 0.0, "open_deg": 100.0, "open_above_deg": 75.0},
    },
    "cameras": {
        "controls": "camera-controls.yaml",     # missing file: cameras run on their own automatic settings
        "brightness_targets": "camera-brightness.json",   # missing file: no brightness calibration
        "view_reference": {"image": "overhead-reference.jpg", "landmarks": "overhead-landmarks.json"},
    },
    "inference": {
        "checkpoint": None,      # a note for people: which model this task is served with
        "server": {"host": "127.0.0.1", "port": 8766},   # where the policy client connects (local tunnel end)
        "ssh_host": None,        # ~/.ssh/config host the policy server runs on; b601_rollout.py tunnels to it. None: no tunnel
        "remote_port": 8001,     # the policy server's port on that host
        "action_horizon": 50,
        "executor": {},                         # b601_chunk_executor.ExecutorConfig fields
        # How the pictures were prepared for policies that were not trained on the whole letterboxed picture:
        # {the name the server announces as image_prep: {module: <.py>, overhead_patch: <.png or null>}}.
        # The module is the training's own file, with prep_overhead(rgb, patch) and prep_wrist(rgb) -> 224x224.
        "image_prep": {},
    },
    "training": {},              # free for your own training scripts; the platform does not read it
}

RIG_DEFAULTS = {
    "python": None,
    "runtime": None,
    "follower": {"port": "can0@1000000", "id": "follower1"},
    "leader": {"port": "COM3", "baudrate": 1_000_000, "id": "rebot_arm_102_leader"},
    "cameras": {
        "common": {"type": "opencv", "backend": 700, "fourcc": "MJPG", "width": 640, "height": 480, "fps": 30},
        "rotation": {"wrist": 180, "overhead": 0},
        "layouts": [],
    },
    "web": {"port": 11024},     # the capture page; its 「手机」 button opens the same port to the local network
    "default_task": None,
    "data_root": None,          # recordings of a task go to <data_root>/<task name> ...
    "task_data_roots": {},      # ... unless this PC keeps that task's data elsewhere: {task name: directory}
    "extra_programs": [],       # this PC's own programs on the capture page's drop-down (Rig.extra_programs)
}
# Arguments of an extra program reach its script through a .cmd line, so only characters cmd passes on unchanged.
SAFE_ARGUMENT = re.compile(r"[\w.:/\\=+,@-]+")
UNSAFE_IN_PATH = '"%!^&|<>'


class ConfigError(RuntimeError):
    """A rig or task file is missing or wrong; the message says which and how to fix it."""


class Section(dict):
    """A dict with attribute access for nested sections: task.gripper.grip_torque_nm."""

    def __getattr__(self, key):
        try:
            value = self[key]
        except KeyError:
            raise AttributeError(key) from None
        return Section(value) if isinstance(value, dict) else value


def merged(defaults, override):
    out = copy.deepcopy(defaults)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merged(out[key], value)
        else:
            out[key] = value
    return out


def read_yaml(path, what):
    try:
        with Path(path).open(encoding="utf-8") as file:
            data = yaml.safe_load(file)
    except FileNotFoundError:
        raise ConfigError(f"找不到{what}：{path}") from None
    except yaml.YAMLError as exc:
        raise ConfigError(f"{what}不是有效的 YAML：{path}\n{exc}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{what}的最外层应是键值对：{path}")
    return data


class Rig(Section):
    @property
    def file(self):
        return Path(self["_file"])

    def path(self, value):
        """A path from the rig file: absolute, or relative to the rig file's directory."""
        path = Path(os.path.expandvars(str(value)))
        return path if path.is_absolute() else (self.file.parent / path).resolve()

    def runtime_dir(self):
        """B601_RUNTIME wins (the .cmd launchers set it), then the rig file."""
        value = os.environ.get("B601_RUNTIME") or self.get("runtime")
        if not value:
            raise ConfigError(f"没有设置运行时目录：请设置环境变量 B601_RUNTIME，或在 {self.file} 里填 runtime。")
        return Path(value)

    def leader_port(self):
        """B601_LEADER_PORT wins (the COM number moves with the USB port), then the rig file."""
        return os.environ.get("B601_LEADER_PORT") or self.leader.port

    def camera_layouts(self):
        """[(name, when_present usb id or None, {role: (usb ids...)})], in the order to try."""
        layouts = []
        for index, layout in enumerate(self.cameras.get("layouts") or []):
            roles = {role: tuple(layout[role]) for role in ("wrist", "overhead") if layout.get(role)}
            if set(roles) != {"wrist", "overhead"}:
                raise ConfigError(f"{self.file} 的 cameras.layouts 第 {index + 1} 项要同时写 wrist 和 overhead。")
            layouts.append((layout.get("name", f"接法 {index + 1}"), layout.get("when_present"), roles))
        if not layouts:
            raise ConfigError(f"{self.file} 里没有 cameras.layouts（两台相机的 USB 实例 ID）。")
        if layouts[-1][1] is not None:
            raise ConfigError(f"{self.file} 的 cameras.layouts 最后一项是兜底接法，不能写 when_present。")
        return layouts

    def extra_programs(self):
        """This PC's own programs for the capture page (rig/example.yaml, extra_programs; none by default):
        [{"name", "script": absolute Path, "options": [(label, [args])]}]. The page starts the script with the
        platform's Python in its own console window, like its own recorders."""
        programs = []
        for index, entry in enumerate(self.get("extra_programs") or [], 1):
            where = f"{self.file} 的 extra_programs 第 {index} 项"
            if not isinstance(entry, dict):
                raise ConfigError(f"{where}要写成 name、script、options 三项。")
            name, script, options = entry.get("name"), entry.get("script"), entry.get("options")
            if not isinstance(name, str) or not name.strip():
                raise ConfigError(f"{where}要写 name（下拉框里显示的名字）。")
            if not isinstance(script, str) or Path(script).suffix.lower() != ".py":
                raise ConfigError(f"{where}的 script 要写一个 .py 文件的路径。")
            if any(char in script for char in UNSAFE_IN_PATH):
                raise ConfigError(f"{where}的 script 路径里不能有 {' '.join(UNSAFE_IN_PATH)} 这些字符。")
            if not isinstance(options, list) or not options:
                raise ConfigError(f"{where}要写 options：至少一个选项，每个写 label 和 args。")
            parsed = []
            for number, option in enumerate(options, 1):
                label = option.get("label") if isinstance(option, dict) else None
                if not isinstance(label, str) or not label.strip():
                    raise ConfigError(f"{where}的第 {number} 个选项要写 label（下拉框里显示的名字）。")
                args = option.get("args") or []
                args = args.split() if isinstance(args, str) else args
                if not isinstance(args, list) or not all(isinstance(a, str) and SAFE_ARGUMENT.fullmatch(a) for a in args):
                    raise ConfigError(f"{where}的「{label}」：args 只能写不带空格和引号、& 之类符号的参数，"
                                      "例如 [--mode, eval]。")
                parsed.append((label.strip(), list(args)))
            programs.append({"name": name.strip(), "script": self.path(script).resolve(), "options": parsed})
        return programs


class Task(Section):
    @property
    def dir(self):
        return Path(self["_dir"])

    def path(self, value):
        """A path from the task file: absolute, or relative to the task directory. None stays None."""
        if not value:
            return None
        path = Path(value)
        return path if path.is_absolute() else (self.dir / path).resolve()

    @property
    def data_root(self):
        return Path(self["_data_root"])

    @property
    def recordings_dir(self):
        return self.data_root / "recordings"

    @property
    def training_dir(self):
        return self.data_root / "training"

    @property
    def corrections_dir(self):
        return self.data_root / "corrections" / self.name

    @property
    def state_dir(self):
        return STATE_DIR / self.name

    @property
    def start_pose_file(self):
        return self.path(self.start_pose)

    @property
    def camera_controls_file(self):
        return self.path(self.cameras.controls)

    @property
    def brightness_targets_file(self):
        return self.path(self.cameras.brightness_targets)

    @property
    def brightness_current_file(self):
        return self.state_dir / "camera-brightness-current.json"

    @property
    def view_reference_files(self):
        ref = self.cameras.view_reference or {}
        return self.path(ref.get("image")), self.path(ref.get("landmarks"))

    def image_prep_files(self, name):
        """(module, overhead patch or None) that this task uses for a server announcing image_prep = name."""
        known = self.inference.image_prep or {}
        entry = known.get(name)
        if entry is None:
            raise ConfigError(f"推理服务要求的画面处理方式「{name}」，任务「{self.title}」没有配置"
                              f"（已配置：{'、'.join(known) or '无'}）。先确认连的是这个任务的模型；"
                              f"是的话，在 {self['_file']} 的 inference.image_prep 里加上训练时用的处理代码，再上真机。")
        if not isinstance(entry, dict) or not entry.get("module") or set(entry) - {"module", "overhead_patch"}:
            raise ConfigError(f"{self['_file']} 的 inference.image_prep「{name}」要写 module（训练用的 .py），"
                              "可以再写 overhead_patch（遮挡图），不能有别的项。")
        files = self.path(entry["module"]), self.path(entry.get("overhead_patch"))
        for file in files:
            if file is not None and not file.is_file():
                raise ConfigError(f"找不到画面处理「{name}」要用的文件：{file}")
        return files

    @property
    def dry_run_instruction(self):
        """Task text of dry runs (b601_rollout --dry-run): marked, so it never mixes into training data."""
        text = self.instruction
        return "Dry run (not for training): " + text[:1].lower() + text[1:]

    def camera_controls(self):
        """{role: {control: value}} from the task's camera-controls.yaml; {} when there is none."""
        path = self.camera_controls_file
        if path is None or not path.is_file():
            return {}
        data = read_yaml(path, "相机参数文件")
        return {role: dict(values or {}) for role, values in data.items()}

    def executor_config(self, **overrides):
        """b601_chunk_executor.ExecutorConfig from inference.executor (+ action_horizon)."""
        from b601_chunk_executor import ExecutorConfig
        values = dict(self.inference.executor or {})
        values.setdefault("horizon", self.inference.action_horizon)
        if "arm_max_step_deg" in values:
            values["arm_max_step_deg"] = tuple(values["arm_max_step_deg"])
        values.update(overrides)
        return ExecutorConfig(**values)


def rig_file():
    """B601_RIG, else rig/local.yaml (this PC, made by setup.cmd)."""
    if os.environ.get("B601_RIG"):
        return Path(os.environ["B601_RIG"])
    return REPO / "rig" / "local.yaml"


@lru_cache(maxsize=4)
def load_rig(path=None):
    path = Path(path or rig_file()).resolve()
    if not path.is_file():
        raise ConfigError(f"还没有本机配置 {path}：先双击平台文件夹里的 setup.cmd。")
    data = read_yaml(path, "本机硬件配置")
    if data.get("schema", SCHEMA) != SCHEMA:
        raise ConfigError(f"{path} 的 schema 是 {data.get('schema')}，平台只认 {SCHEMA}。")
    rig = Rig(merged(RIG_DEFAULTS, data))
    rig["_file"] = str(path)
    return rig


def available_tasks():
    if not TASKS_DIR.is_dir():
        return []
    return sorted(p.parent.name for p in TASKS_DIR.glob("*/task.yaml") if not p.parent.name.startswith("_"))


def task_file(selector):
    """tasks/<name>/task.yaml for a name; a directory or a .yaml path is taken as given."""
    candidate = Path(selector)
    if candidate.suffix.lower() in (".yaml", ".yml"):
        return candidate.resolve()
    if candidate.is_absolute() or os.sep in str(selector) or "/" in str(selector):
        return (candidate / "task.yaml").resolve()
    return (TASKS_DIR / str(selector) / "task.yaml").resolve()


def selected_name(rig=None):
    rig = rig or load_rig()
    selector = os.environ.get("B601_TASK") or rig.get("default_task")
    if not selector:
        raise ConfigError("没有选任务：请设置环境变量 B601_TASK，或在 "
                          f"{rig.file} 里填 default_task。可选：{'、'.join(available_tasks()) or '（tasks/ 下还没有任务）'}")
    return str(selector)


@lru_cache(maxsize=8)
def load_task(selector=None, rig_path=None):
    rig = load_rig(rig_path)
    path = task_file(selector or selected_name(rig))
    if not path.is_file():
        raise ConfigError(f"找不到任务配置 {path}。可选：{'、'.join(available_tasks()) or '（无）'}。"
                          "新任务用 python platform/new_task.py <名字> 从模板生成。")
    data = read_yaml(path, "任务配置")
    if data.get("schema", SCHEMA) != SCHEMA:
        raise ConfigError(f"{path} 的 schema 是 {data.get('schema')}，平台只认 {SCHEMA}。")
    for key in ("name", "title", "instruction"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ConfigError(f"{path} 缺少 {key}（必须是非空文字）。")
    if data["name"] != path.parent.name:
        raise ConfigError(f"{path} 的 name 是「{data['name']}」，和目录名「{path.parent.name}」不一致。")
    task = Task(merged(TASK_DEFAULTS, data))
    task["_dir"] = str(path.parent)
    task["_file"] = str(path)
    on_this_pc = (rig.get("task_data_roots") or {}).get(task.name)
    if on_this_pc:
        root = rig.path(on_this_pc)
    elif task.capture.data_root:
        root = task.path(task.capture.data_root)
    elif rig.get("data_root"):
        root = rig.path(rig.data_root) / task.name
    else:
        raise ConfigError(f"{path} 没有 capture.data_root，{rig.file} 也没有 data_root：不知道录像放哪。")
    task["_data_root"] = str(root)
    unknown = set(data) - set(TASK_DEFAULTS) - {"schema", "name", "title", "instruction", "started", "ended"}
    if unknown:
        raise ConfigError(f"{path} 里有平台不认识的项：{'、'.join(sorted(unknown))}（拼错了？）")
    return task


def current_task():
    """The task this process works on (B601_TASK, else the rig default). Cached per process."""
    return load_task()


def current_rig():
    return load_rig()


def describe(task, rig):
    lines = [f"任务：{task.name}（{task.title}）  {task.dir}",
             f"任务文本：{task.instruction}",
             f"本机配置：{rig.file}",
             f"录像目录：{task.recordings_dir}"]
    files = [("起始位", task.start_pose_file), ("相机参数", task.camera_controls_file),
             ("亮度目标", task.brightness_targets_file), ("机位参考图", task.view_reference_files[0]),
             ("机位标志", task.view_reference_files[1])]
    for label, path in files:
        state = "有" if path and path.is_file() else "没有（跳过对应功能）"
        lines.append(f"{label}：{state}  {path}")
    return "\n".join(lines)


def main(argv):
    if argv[:1] == ["--list"]:
        print("\n".join(available_tasks()))
        return 0
    try:
        print(describe(current_task(), current_rig()))
    except ConfigError as exc:
        print(f"配置有问题：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
