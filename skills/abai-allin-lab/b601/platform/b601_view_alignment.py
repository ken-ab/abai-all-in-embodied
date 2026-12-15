"""俯视机位检查：把当前俯视画面和保存的参考画面比对，看两个固定标志区域有没有移动。

Reference: overhead-reference.jpg (a recorder frame, native 640x480) and overhead-landmarks.json
(1-2 boxes around things that never move, e.g. the mat logo and a taped mat corner).
Each box is found again by normalised template matching near its old place (then anywhere,
for a large move). With two boxes the page also reports rotation and distance change.
A box covered by the arm scores low and is ignored, so occlusion is not reported as a move.
"""

import json
import math
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


from b601_task import current_task

HERE = Path(__file__).resolve().parent
# The task's reference (task.yaml cameras.view_reference); missing files: no position check.
REFERENCE, LANDMARKS = current_task().view_reference_files
NOTICE_PX = 8          # about 1.3 % of the width; a policy that sees 224 px gets ~3 px of it
NOTICE_DEG = 1.0
NOTICE_SCALE = 0.02
MATCH_MIN = 0.75
SEARCH_PX = 60
UNIQUE_BELOW = 0.6     # best look-alike elsewhere in the reference must score below this
# Two marks on a rigid scene move together. A larger disagreement means one was matched on
# something covering it (e.g. the gripper), so only the more reliable mark is used.
CONSISTENT_DEG = 4.0
CONSISTENT_SCALE = 0.06


def has_reference():
    return REFERENCE is not None and LANDMARKS is not None and REFERENCE.is_file() and LANDMARKS.is_file()


@lru_cache(maxsize=2)
def _load(stamp):
    grey = cv2.imdecode(np.frombuffer(REFERENCE.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
    spec = json.loads(LANDMARKS.read_text(encoding="utf-8"))
    marks = []
    for mark in spec["landmarks"]:
        x0, y0, x1, y1 = (int(v) for v in mark["box"])
        if not (0 <= x0 < x1 <= grey.shape[1] and 0 <= y0 < y1 <= grey.shape[0]):
            raise ValueError(f"标志区域超出参考画面：{mark}")
        patch = grey[y0:y1, x0:x1].copy()
        # A mark is unique when nothing else in the reference looks like it. A plain dark/white
        # corner is not: a black finger over the white table can look the same.
        scores = cv2.matchTemplate(grey, patch, cv2.TM_CCOEFF_NORMED)
        w, h = x1 - x0, y1 - y0
        scores[max(0, y0 - h // 2):y0 + h // 2 + 1, max(0, x0 - w // 2):x0 + w // 2 + 1] = -1
        marks.append({"name": mark["name"], "box": [x0, y0, x1, y1], "patch": patch,
                      "unique": float(scores.max()) < UNIQUE_BELOW})
    return grey.shape, marks


def reference():
    """(image shape, landmarks) or None. Reloaded automatically when the files change."""
    if not has_reference():
        return None
    return _load((REFERENCE.stat().st_mtime_ns, LANDMARKS.stat().st_mtime_ns))


def _match(grey, patch, box, search):
    h, w = patch.shape
    if search is None:
        ox, oy, region = 0, 0, grey
    else:
        ox, oy = max(0, box[0] - search), max(0, box[1] - search)
        region = grey[oy:min(grey.shape[0], box[1] + h + search), ox:min(grey.shape[1], box[0] + w + search)]
    if region.shape[0] < h or region.shape[1] < w:
        return 0.0, (box[0], box[1])
    result = cv2.matchTemplate(region, patch, cv2.TM_CCOEFF_NORMED)
    _, score, _, (u, v) = cv2.minMaxLoc(result)
    return float(score), (ox + u, oy + v)


def _centre(box):
    return np.array([(box[0] + box[2]) / 2, (box[1] + box[3]) / 2])


def _turn_and_scale(a, b):
    before = _centre(b["box"]) - _centre(a["box"])
    after = _centre(b["now"]) - _centre(a["now"])
    turn = math.degrees(math.atan2(after[1], after[0]) - math.atan2(before[1], before[0]))
    # Image y points down, so a positive angle is clockwise on screen.
    return (turn + 180) % 360 - 180, float(np.linalg.norm(after) / np.linalg.norm(before) - 1)


def _describe(seen, missing, dx, dy, rotation, scale):
    parts = []
    horizontal = f"偏{'右' if dx > 0 else '左'} {abs(dx):.0f} 像素" if abs(dx) >= 2 else ""
    vertical = f"偏{'下' if dy > 0 else '上'} {abs(dy):.0f} 像素" if abs(dy) >= 2 else ""
    if horizontal or vertical:
        parts.append("画面里的标志比参考位置" + "、".join(p for p in (horizontal, vertical) if p))
    if rotation is not None and abs(rotation) >= 0.3:
        parts.append(f"画面{'顺' if rotation > 0 else '逆'}时针转了 {abs(rotation):.1f}°")
    if scale is not None and abs(scale) >= 0.005:
        parts.append(f"画面{'放大' if scale > 0 else '缩小'}了 {abs(scale) * 100:.1f}%（相机{'离近' if scale > 0 else '离远'}了）")
    text = "；".join(parts) if parts else "和参考位置一致"
    if missing:
        text += f"。{'、'.join(m['name'] for m in missing)}被挡住或认不出，只按{seen[0]['name']}判断"
    return text


def alignment(bgr):
    ref = reference()
    report = {"valid": False, "status": "unset" if ref is None else "unknown", "threshold": NOTICE_PX}
    if ref is None or bgr is None or bgr.shape[:2] != ref[0]:
        return report
    grey = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    marks = []
    for mark in ref[1]:
        score, (x, y) = _match(grey, mark["patch"], mark["box"], SEARCH_PX)
        if score < MATCH_MIN:  # a large move: look over the whole frame
            wide, (wx, wy) = _match(grey, mark["patch"], mark["box"], None)
            if wide > score:
                score, x, y = wide, wx, wy
        x0, y0, x1, y1 = mark["box"]
        dx, dy = x - x0, y - y0
        marks.append({"name": mark["name"], "score": round(score, 3), "found": score >= MATCH_MIN,
                      "unique": mark["unique"], "dx": int(dx), "dy": int(dy), "shift": round(math.hypot(dx, dy), 1),
                      "box": [x0, y0, x1, y1], "now": [int(x), int(y), int(x + x1 - x0), int(y + y1 - y0)]})
    report["landmarks"] = marks
    seen = [m for m in marks if m["found"]]
    rotation = scale = None
    if len(seen) == 2:
        rotation, scale = _turn_and_scale(*seen)
        if abs(rotation) > CONSISTENT_DEG or abs(scale) > CONSISTENT_SCALE:
            keep = max(seen, key=lambda m: (m["unique"], m["score"]))
            for m in seen:
                if m is not keep:
                    m["found"] = False
            seen, rotation, scale = [keep], None, None
    missing = [m for m in marks if not m["found"]]
    if not seen or not any(m["unique"] for m in seen):
        named = "、".join(m["name"] for m in seen)
        report.update(status="lost", message=(
            f"只认出{named}，它单独判断不可靠，暂不下结论" if seen else
            "两个标志都认不出：可能被挡住，或者相机、垫子动得很多"))
        return report
    dx = float(np.mean([m["dx"] for m in seen]))
    dy = float(np.mean([m["dy"] for m in seen]))
    shifted = (max(m["shift"] for m in seen) >= NOTICE_PX
               or (rotation is not None and abs(rotation) >= NOTICE_DEG)
               or (scale is not None and abs(scale) >= NOTICE_SCALE))
    report.update(
        valid=True, status="shifted" if shifted else "aligned", dx=round(dx, 1), dy=round(dy, 1),
        rotation=None if rotation is None else round(rotation, 2),
        scale=None if scale is None else round(scale, 4),
        message=_describe(seen, missing, dx, dy, rotation, scale),
    )
    return report
