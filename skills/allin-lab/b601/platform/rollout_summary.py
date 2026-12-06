"""模型跑了几批以后数一数：做成几条，其中几条全程没人接管。只读录像目录里的 rollout-episodes.jsonl。

    python platform/rollout_summary.py                      当前任务的全部推理批次，按检查点分开数
    python platform/rollout_summary.py capture-20260101     只数目录名以这个开头的

怎么算：作废（X）和空跑不进分母。「自己做成」= 按了 1，而且全程没按过 H 接管。有人用手帮了一把的，现场就该按 0，
程序看不出来。条数少的时候百分比晃得很厉害，所以后面都带 95% 区间（Wilson）。
"""

import json
from math import sqrt
from pathlib import Path
import sys


def wilson(successes, total, z=1.96):
    """(low, high) of the 95 % Wilson interval."""
    if not total:
        return 0.0, 1.0
    rate, spread = successes / total, z * z / total
    middle, half = rate + spread / 2, z * sqrt(rate * (1 - rate) / total + spread / total / 4)
    return (middle - half) / (1 + spread), (middle + half) / (1 + spread)


def read_takes(recordings, prefix=""):
    """One dict per finished take, with its batch name."""
    takes = []
    for file in sorted(Path(recordings).glob(f"{prefix}*/rollout-episodes.jsonl")):
        for line in file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                takes.append({**json.loads(line), "batch": file.parent.name})
    return takes


def count(takes):
    valid = [take for take in takes if take["outcome"] in ("success", "failure")]
    done = [take for take in valid if take["outcome"] == "success"]
    return {"valid": len(valid), "success": len(done), "alone": sum(not take["takeovers"] for take in done),
            "invalid": sum(take["outcome"] == "invalid" for take in takes)}


def share(part, total):
    low, high = wilson(part, total)
    return f"{part}/{total} = {part / total:.1%}（{low:.1%}–{high:.1%}）"


def report(takes):
    lines, groups = [], {}
    for take in takes:
        if take["outcome"] != "dry_run":
            groups.setdefault((take.get("server") or {}).get("checkpoint") or "没记检查点", []).append(take)
    for checkpoint, group in groups.items():
        n = count(group)
        lines.append(f"{checkpoint}\n  {len({take['batch'] for take in group})} 批，有效 {n['valid']} 条，作废 {n['invalid']} 条")
        if n["valid"]:
            lines.append(f"  自己做成      {share(n['alone'], n['valid'])}\n  最后做成（含接管） {share(n['success'], n['valid'])}")
        if n["invalid"]:
            lines.append(f"  作废的全算失败  自己做成 {share(n['alone'], n['valid'] + n['invalid'])}")
    return "\n".join(lines) or "还没有模型推理的记录"


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    from b601_task import ConfigError, current_task
    try:
        task = current_task()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"任务「{task.title}」，{task.recordings_dir}\n{report(read_takes(task.recordings_dir, argv[0] if argv else ''))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
