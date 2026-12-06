"""示例：训练时裁过画面的模型，推理也要用同一份代码（任务配置的 inference.image_prep）。

要有两个函数，都收 480×640 的 RGB uint8，返回 224×224：
  prep_overhead(rgb, patch)   patch 是遮挡图，没配置时是 None
  prep_wrist(rgb)
"""
import cv2
import numpy as np

SIZE = 224
OVERHEAD_ROI = (120, 0, 400, 400)          # x, y, w, h
OVERHEAD_MASK = (400, 0, 640, 160)         # x0, y0, x1, y1：整块换成 patch，遮住不相干的东西


def letterbox(rgb, size=SIZE):
    h, w = rgb.shape[:2]
    s = size / max(h, w)
    nh, nw = round(h * s), round(w * s)
    r = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA)
    if (nh, nw) == (size, size):
        return r
    out = np.zeros((size, size, 3), np.uint8)
    y, x = (size - nh) // 2, (size - nw) // 2
    out[y:y + nh, x:x + nw] = r
    return out


def prep_overhead(rgb, patch=None):
    if rgb.shape != (480, 640, 3):
        raise ValueError(f"俯视画面应为 480×640，拿到 {rgb.shape}")
    if patch is not None:
        x0, y0, x1, y1 = OVERHEAD_MASK
        if patch.shape != (y1 - y0, x1 - x0, 3):
            raise ValueError(f"遮挡图应为 {(y1 - y0, x1 - x0, 3)}，拿到 {patch.shape}")
        rgb = rgb.copy()
        rgb[y0:y1, x0:x1] = patch
    x, y, w, h = OVERHEAD_ROI
    return letterbox(rgb[y:y + h, x:x + w])


def prep_wrist(rgb):
    return letterbox(rgb)
