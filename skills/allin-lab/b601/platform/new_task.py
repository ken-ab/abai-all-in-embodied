"""Start a new task: copy tasks/_template to tasks/<name> and fill in its name, title and instruction.

    python platform/new_task.py cable-routing --title 理线 --instruction "Route the cable through the clips."

Afterwards (see the README, "新建一个任务"): set B601_TASK=<name> (or the rig's default_task), tune the
cameras on the 相机参数 page and save, record a first batch. The start pose, view reference and
brightness targets are optional; without them the platform skips the matching checks.
"""

import argparse
from datetime import date
from pathlib import Path
import re
import shutil
import sys

from b601_task import TASKS_DIR, ConfigError, load_task, rig_file

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def yaml_text(value):
    """A one-line YAML scalar: plain when safe, else double-quoted."""
    import yaml
    dumped = yaml.safe_dump(value, allow_unicode=True, default_flow_style=True, width=10_000).strip()
    return dumped.removesuffix("\n...").strip()


def create(name, title, instruction, *, tasks_dir=TASKS_DIR, started=None):
    if not NAME.fullmatch(name):
        raise ConfigError(f"任务名「{name}」只能用英文小写字母、数字和短横线，例如 cable-routing。")
    if not title.strip() or not instruction.strip():
        raise ConfigError("标题和任务文本都不能为空。")
    template = Path(tasks_dir) / "_template"
    target = Path(tasks_dir) / name
    if target.exists():
        raise ConfigError(f"{target} 已经存在。")
    shutil.copytree(template, target)
    path = target / "task.yaml"
    text = path.read_text(encoding="utf-8")
    replacements = {
        r"^name: my-new-task\b.*$": f"name: {name}",
        r"^title: 新任务\b.*$": f"title: {yaml_text(title.strip())}",
        r"^instruction: Do the task\.\s.*$|^instruction: Do the task\.$": f"instruction: {yaml_text(instruction.strip())}",
        r"^started: 2026-01-01\b.*$": f"started: {(started or date.today()).isoformat()}",
        r"<data_root>/my-new-task$": f"<data_root>/{name}",
    }
    for pattern, new in replacements.items():
        text, count = re.subn(pattern, new, text, count=1, flags=re.M)
        if not count:
            shutil.rmtree(target)
            raise ConfigError(f"模板 task.yaml 的格式变了，找不到「{pattern}」，没有生成。")
    path.write_text(text, encoding="utf-8")
    readme = target / "README.md"
    if readme.is_file():
        readme.write_text(readme.read_text(encoding="utf-8").replace("{{TITLE}}", title.strip())
                          .replace("{{INSTRUCTION}}", instruction.strip()), encoding="utf-8")
    try:
        load_task(str(target))
    except ConfigError:
        shutil.rmtree(target)
        raise
    return target


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name", help="任务名：英文小写加短横线，也是目录名")
    parser.add_argument("--title", required=True, help="网页上显示的中文标题")
    parser.add_argument("--instruction", required=True, help="给模型的任务文本（采集、训练、推理三处一致）")
    args = parser.parse_args(argv)
    try:
        target = create(args.name, args.title, args.instruction)
    except ConfigError as exc:
        print(f"没有生成：{exc}", file=sys.stderr)
        return 1
    print(f"已生成 {target}\n"
          f"下一步：\n"
          f"  1. 打开 {target / 'task.yaml'}，看一遍标了「必改」「可改」的项（夹爪力、提示语）。\n"
          f"  2. 选这个任务：把 {rig_file()} 的 default_task 改成 {args.name}（或设 $env:B601_TASK），再开网页。\n"
          f"  3. 在「相机参数」页调好两台相机并保存；之后按 README「新建一个任务」继续。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
