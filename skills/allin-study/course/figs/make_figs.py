"""12 站里的配图。曲线、箭头和数字都是按正文的公式算出来的，不是手描的。

    python make_figs.py            全部重画
    python make_figs.py 03 04      只画这几站

只用 Python 自带的库。画完用 scripts/svg_to_png.mjs 查字有没有出框、压在一起，再打开看一遍。
颜色全篇一个意思：蓝 = 噪声，橙 = 数据和真实动作，绿 = 网络给出的，灰 = 其他。
"""
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FONT = "'PingFang SC','Hiragino Sans GB','Microsoft YaHei','Noto Sans CJK SC',sans-serif"
INK, GREY, LIGHT, FAINT = "#111827", "#6B7280", "#9CA3AF", "#E5E7EB"
BLUE, ORANGE, GREEN, RED = "#4F46E5", "#EA580C", "#059669", "#DC2626"
BLUE_BG, ORANGE_BG, GREEN_BG, GREY_BG = "#EEF2FF", "#FFF7ED", "#ECFDF5", "#F9FAFB"
EDGE = {BLUE_BG: "#A5B4FC", ORANGE_BG: "#FDBA74", GREEN_BG: "#6EE7B7", GREY_BG: LIGHT, "#fff": LIGHT}
FIGS = {}


def figure(name):
    def keep(draw):
        FIGS[name] = draw
        return draw
    return keep


def n(v):
    return f"{v:.1f}".rstrip("0").rstrip(".")


class Svg:
    def __init__(self, w, h):
        self.w, self.h, self.out, self.colors = w, h, [], set()

    def add(self, s):
        self.out.append(s)

    def text(self, x, y, s, size=15, color=INK, anchor="start", bold=False, halo=False):
        """halo：字外面描一圈白边，压在线上也看得清。"""
        s = s.replace("&", "&amp;").replace("<", "&lt;")
        weight = (' font-weight="700"' if bold else "") + (' stroke="#fff" stroke-width="4" paint-order="stroke"' if halo else "")
        self.add(f'<text x="{n(x)}" y="{n(y)}" font-size="{size}" fill="{color}" text-anchor="{anchor}"{weight}>{s}</text>')

    def box(self, x, y, w, h, title, sub=None, fill=GREY_BG, dash=False, size=15, sub_color=GREY, edge=None):
        """一个圆角框，标题居中，下面一行小字（sub 可以是几行）。"""
        subs = [sub] if isinstance(sub, str) else list(sub or [])
        line = 21
        top = y + h / 2 - (len(subs) * line) / 2 + size * 0.36
        style = ' stroke-dasharray="5 4"' if dash else ""
        self.add('<g class="bx">')
        self.add(f'<rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" rx="8" fill="{fill}" stroke="{edge or EDGE.get(fill, LIGHT)}"{style}/>')
        self.text(x + w / 2, top, title, size, anchor="middle", bold=True)
        for i, s in enumerate(subs):
            self.text(x + w / 2, top + line * (i + 1), s, 13, sub_color, "middle")
        self.add("</g>")

    def line(self, pts, color=GREY, width=1.6, dash=None, arrow=False, opacity=None):
        d = "M" + " L".join(f"{n(x)} {n(y)}" for x, y in pts)
        extra = (f' stroke-dasharray="{dash}"' if dash else "") + (f' opacity="{opacity}"' if opacity else "")
        if arrow:
            self.colors.add(color)
            extra += f' marker-end="url(#a{color[1:]})"'
        self.add(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linejoin="round"{extra}/>')

    def dot(self, x, y, r=4, color=INK, hollow=False):
        fill = f'fill="#fff" stroke="{color}" stroke-width="1.8"' if hollow else f'fill="{color}"'
        self.add(f'<circle cx="{n(x)}" cy="{n(y)}" r="{n(r)}" {fill}/>')

    def rect(self, x, y, w, h, fill, opacity=None, stroke=None):
        self.add(f'<rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" fill="{fill}"'
                 + (f' opacity="{opacity}"' if opacity else "") + (f' stroke="{stroke}"' if stroke else "") + "/>")

    def save(self, path):
        markers = "".join(f'<marker id="a{c[1:]}" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="11" markerHeight="11" orient="auto">'
                          f'<path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>' for c in sorted(self.colors))
        path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" font-family="{FONT}" font-size="15">\n'
                        + (f"<defs>{markers}</defs>\n" if markers else "") + f'<rect width="{self.w}" height="{self.h}" fill="#fff"/>\n'
                        + "\n".join(self.out) + "\n</svg>\n", encoding="utf-8", newline="\n")


class Plot:
    """坐标框：把 (横轴值, 纵轴值) 换成画布上的位置。"""

    def __init__(self, svg, x, y, w, h, xr, yr, xlabel="", ylabel="", xticks=(), yticks=(), title=""):
        self.s, self.x, self.y, self.w, self.h, self.xr, self.yr = svg, x, y, w, h, xr, yr
        for v, label in yticks:
            svg.line([(x, self.at(0, v)[1]), (x + w, self.at(0, v)[1])], FAINT, 1)
            svg.text(x - 8, self.at(0, v)[1] + 5, label, 13, GREY, "end")
        svg.line([(x, y), (x, y + h), (x + w, y + h)], LIGHT, 1.2)
        for v, label in xticks:
            svg.text(self.at(v, 0)[0], y + h + 20, label, 13, GREY, "middle")
        if xlabel:
            svg.text(x + w / 2, y + h + 41, xlabel, 13, GREY, "middle")
        if ylabel:
            svg.text(x - 8, y - 12, ylabel, 13, GREY, "start")
        if title:
            svg.text(x + w / 2, y - 34, title, 15, INK, "middle", True)

    def at(self, a, b):
        return (self.x + (a - self.xr[0]) / (self.xr[1] - self.xr[0]) * self.w,
                self.y + self.h - (b - self.yr[0]) / (self.yr[1] - self.yr[0]) * self.h)

    def curve(self, pts, **kw):
        self.s.line([self.at(a, b) for a, b in pts], **kw)

    def dot(self, a, b, r=4, color=INK, hollow=False):
        self.s.dot(*self.at(a, b), r, color, hollow)


# ---------- 第 3、4 站的例子：同一个画面，真实动作一半是 -1（走左边），一半是 +1（走右边） ----------

def mean_action(x, t):
    """站在 (x, t) 这个位置，真实动作平均是多少。噪声是标准高斯，x = (1-t)·噪声 + t·动作。"""
    return math.tanh(t * x / (1 - t) ** 2)


def velocity(x, t):
    return (mean_action(x, t) - x) / (1 - t)


def flow(x, steps):
    path = [(0.0, x)]
    for i in range(steps):
        x += velocity(x, i / steps) / steps
        path.append(((i + 1) / steps, x))
    return path


NOISES = [-1.9, -1.35, -1.0, -0.7, -0.45, -0.22, 0.12, 0.4, 0.62, 0.9, 1.3, 1.75]
TARGETS = [1, -1, -1, 1, -1, 1, -1, -1, 1, 1, -1, 1]
T_TICKS = [(0, "0"), (0.5, "0.5"), (1, "1")]
A_TICKS = [(-2, "−2"), (-1, "−1"), (0, "0"), (1, "+1"), (2, "+2")]


@figure("03-1-训练和推理")
def _():
    s = Svg(880, 372)
    p = Plot(s, 60, 74, 330, 220, (0, 1), (-1.5, 2.5), "生成时间 t", "动作的值", [(0, "0"), (0.3, "0.3"), (1, "1")],
             [(-1, "−1"), (0, "0"), (1, "1"), (2, "2")], "训练：答案已知，只问一个点")
    p.curve([(0, -1), (1, 2)], color=LIGHT, width=1.6, dash="5 4")
    p.curve([(0.3, -0.1), (0.62, 0.86)], color=ORANGE, width=2.6, arrow=True)
    p.curve([(0.3, -0.1), (0.64, 0.648)], color=GREEN, width=2.6, arrow=True)
    p.dot(0, -1, 6, BLUE); p.dot(1, 2, 6, ORANGE); p.dot(0.3, -0.1, 5, INK)
    x, y = p.at(0, -1); s.text(x + 12, y + 20, "噪声 −1", 13, BLUE, halo=True)
    x, y = p.at(1, 2); s.text(x - 12, y - 8, "真实动作 2", 13, ORANGE, "end", halo=True)
    x, y = p.at(0.3, -0.1); s.text(x + 10, y + 22, "t = 0.3 时在 −0.1", 13, INK, halo=True)
    x, y = p.at(0.62, 0.86); s.text(x - 10, y - 10, "答案：3", 13, ORANGE, "end", halo=True)
    x, y = p.at(0.64, 0.648); s.text(x + 10, y + 12, "网络说：2.2", 13, GREEN, halo=True)
    q = Plot(s, 510, 74, 330, 220, (0, 1), (-1.5, 2.5), "生成时间 t", "动作的值", T_TICKS,
             [(-1, "−1"), (0, "0"), (1, "1"), (2, "2")], "推理：从噪声出发，问 10 次，走 10 步")
    for i in range(10):
        q.curve([(i / 10, -1 + 0.3 * i), ((i + 1) / 10, -0.7 + 0.3 * i)], color=GREEN, width=2, arrow=True)
    for i in range(1, 10):
        q.dot(i / 10, -1 + 0.3 * i, 3, GREEN)
    q.dot(0, -1, 6, BLUE); q.dot(1, 2, 6, GREEN)
    x, y = q.at(0, -1); s.text(x + 12, y + 20, "随机抽一个噪声", 13, BLUE, halo=True)
    x, y = q.at(1, 2); s.text(x - 14, y - 10, "走到这里就是输出的动作", 13, GREEN, "end", halo=True)
    s.text(60, 360, "这里画的是一个数。真实的动作块有几百个数，每个数都这样走，而且是一起走。", 13, GREY)
    return s


@figure("03-2-直线会相交，走出来的路不相交")
def _():
    s = Svg(880, 396)
    p = Plot(s, 60, 74, 330, 240, (0, 1), (-2.2, 2.2), "生成时间 t", "动作的值", T_TICKS, A_TICKS, "训练时连的直线：互相穿过")
    for e, a in zip(NOISES, TARGETS):
        p.curve([(0, e), (1, a)], color=LIGHT, width=1.5)
        p.dot(0, e, 4, BLUE)
    q = Plot(s, 510, 74, 330, 240, (0, 1), (-2.2, 2.2), "生成时间 t", "动作的值", T_TICKS, A_TICKS, "照学到的速度走：谁也不穿过谁")
    for e in NOISES:
        q.curve([pt for i, pt in enumerate(flow(e, 400)) if i % 8 == 0], color=LIGHT, width=1.5)
        q.dot(0, e, 4, BLUE)
    path = flow(0.4, 4)
    q.curve(path, color=GREEN, width=2.8)
    for a, b in path[1:]:
        q.dot(a, b, 4, GREEN)
    for plot in (p, q):
        plot.dot(1, 1, 7, ORANGE); plot.dot(1, -1, 7, ORANGE)
        x, y = plot.at(1, 1); s.text(x + 12, y + 5, "右", 14, ORANGE, bold=True)
        x, y = plot.at(1, -1); s.text(x + 12, y + 5, "左", 14, ORANGE, bold=True)
    s.text(60, 384, "两边用的是同一批 12 个噪声。右图的灰线走 400 步，绿线是正文手算的那一条，只走 4 步。", 13, GREY)
    return s


@figure("03-3-两条时间轴")
def _():
    s = Svg(880, 430)
    r = random.Random(7)
    noise = [r.gauss(0, 1) for _ in range(50)]
    clean = [1.7 * math.sin(i / 49 * 1.7 * math.pi - 0.4) for i in range(50)]
    rows = [(0.0, "t = 0", "全是噪声"), (0.4, "t = 0.4", "走了 4 步"), (0.8, "t = 0.8", "走了 8 步"), (1.0, "t = 1", "走完 10 步")]
    x0, dx, h = 210, 12.6, 84
    for k, (t, label, note) in enumerate(rows):
        mid = 62 + k * h
        s.rect(x0 - 14, mid - 36, dx * 49 + 28, 72, GREY_BG if k < 3 else GREEN_BG)
        s.text(100, mid - 2, label, 15, INK, "middle", True)
        s.text(100, mid + 19, note, 13, GREY, "middle")
        pts = [(x0 + i * dx, mid - 13 * ((1 - t) * noise[i] + t * clean[i])) for i in range(50)]
        s.line(pts, LIGHT, 1)
        mix = {0.0: BLUE, 0.4: "#4F6FB8", 0.8: "#2E8C8A", 1.0: GREEN}[t]
        for x, y in pts:
            s.dot(x, y, 2.6, mix)
    s.line([(26, 30), (26, 62 + 3 * h + 30)], GREY, 1.8, arrow=True)
    s.add(f'<text transform="translate(18 {62 + 1.5 * h}) rotate(-90)" font-size="14" fill="{INK}" text-anchor="middle" font-weight="700">生成时间：只在模型里走，机器人没有动</text>')
    y = 62 + 3 * h + 56
    s.line([(x0, y), (x0 + dx * 49, y)], GREY, 1.8, arrow=True)
    s.text(x0, y + 24, "第 1 步动作", 13, GREY)
    s.text(x0 + dx * 49, y + 24, "第 50 步动作", 13, GREY, "end")
    s.text(x0 + dx * 24.5, y + 24, "机器人的未来：25 Hz 下一共 2 秒", 14, INK, "middle", True)
    return s


# ---------- 第 1 站 VAE ----------

@figure("01-1-VAE的两半")
def _():
    s = Svg(880, 304)
    s.line([(118, 132), (148, 132)], arrow=True)
    s.line([(260, 132), (290, 132)], arrow=True)
    s.line([(422, 132), (468, 132)], arrow=True)
    s.line([(535, 64), (535, 94)], BLUE, arrow=True)
    s.line([(600, 132), (638, 132)], arrow=True)
    s.line([(750, 132), (778, 132)], arrow=True)
    s.line([(357, 168), (357, 204)], LIGHT, dash="5 4", arrow=True)
    s.line([(828, 164), (828, 204)], LIGHT, dash="5 4", arrow=True)
    s.line([(63, 164), (63, 286), (757, 286), (757, 260)], LIGHT, dash="5 4", arrow=True)
    s.box(8, 100, 110, 64, "数据 x = 3", fill=ORANGE_BG)
    s.box(150, 96, 110, 72, "编码器", "网络", GREEN_BG)
    s.box(292, 96, 130, 72, "μ = 1.2", "σ = 0.5")
    s.box(470, 14, 130, 48, "噪声 ε = 0.6", fill=BLUE_BG)
    s.box(470, 96, 130, 72, "z = 1.5", "1.2 + 0.5 × 0.6")
    s.box(640, 96, 110, 72, "解码器", "网络", GREEN_BG)
    s.box(780, 100, 94, 64, "重建 2.8", fill=GREEN_BG)
    s.box(272, 206, 170, 52, "KL = 1.04", "离标准高斯有多远", "#fff", dash=True)
    s.box(686, 206, 188, 52, "重建误差 = 0.04", "还原得像不像", "#fff", dash=True)
    s.text(8, 38, "训练时用整条；生成时只留 z 和解码器，", 13, GREY)
    s.text(8, 58, "z 直接从标准高斯里抽。", 13, GREY)
    return s


@figure("01-2-潜在空间有没有洞")
def _():
    s = Svg(880, 372)
    r = random.Random(5)
    shades = ["#EA580C", "#B45309", "#F59E0B"]
    far = [(-2.5, 1.7), (2.3, 2.0), (0.7, -2.4)]
    near = [(-0.95, 0.6), (0.95, 0.65), (0.1, -0.95)]
    titles = ["普通自编码器：一个点一个坑", "VAE：每个数据占一片，挤在一起"]
    for k, x0 in enumerate((60, 510)):
        p = Plot(s, x0, 60, 330, 240, (-4.4, 4.4), (-3.2, 3.2), "z 的第 1 个数", "z 的第 2 个数", title=titles[k])
        cx, cy = p.at(0, 0)
        for rad in (1, 2):
            s.add(f'<ellipse cx="{n(cx)}" cy="{n(cy)}" rx="{n(330 / 8.8 * rad)}" ry="{n(240 / 6.4 * rad)}" fill="{BLUE}" opacity="0.07"/>')
        for c in range(3):
            for _ in range(9):
                a, b = (far if k == 0 else near)[c]
                a, b = a + r.gauss(0, 0.16 if k == 0 else 0.42), b + r.gauss(0, 0.16 if k == 0 else 0.36)
                x, y = p.at(a, b)
                if k:
                    s.add(f'<ellipse cx="{n(x)}" cy="{n(y)}" rx="20" ry="20" fill="{shades[c]}" opacity="0.14"/>')
                s.dot(x, y, 3.2, shades[c])
        s.dot(*p.at(0, 0.02), 7, RED, hollow=True)
        x, y = p.at(0, 0)
        if k == 0:
            s.text(x + 14, y + 5, "抽到这里，周围什么都没有", 13, RED, halo=True)
        else:
            s.text(x + 60, y + 92, "抽到哪都有人教过", 13, RED, halo=True)
            s.line([(x + 66, y + 78), (x + 8, y + 10)], RED, 1.2)
    s.text(60, 362, "示意图。三种深浅的橙色是三类数据，浅蓝色的圆是标准高斯，生成时从那里抽 z。", 13, GREY)
    return s


# ---------- 第 2 站 Diffusion ----------

BETA = [1e-4 + (0.02 - 1e-4) * i / 999 for i in range(1000)]      # DDPM 论文的线性噪声表
ABAR = []
for _b in BETA:
    ABAR.append((ABAR[-1] if ABAR else 1.0) * (1 - _b))


def ddpm_path(x, r):
    """数据只有 ±1 两个点时，噪声能精确算出来；这里照 DDPM 的公式走 1000 步。"""
    path = [(0.0, x)]
    for t in range(1000, 0, -1):
        a, big = 1 - BETA[t - 1], ABAR[t - 1]
        clean = math.tanh(math.sqrt(big) * x / (1 - big))
        eps = (x - math.sqrt(big) * clean) / math.sqrt(1 - big)
        x = (x - (1 - a) / math.sqrt(1 - big) * eps) / math.sqrt(a) + (math.sqrt(1 - a) * r.gauss(0, 1) if t > 1 else 0)
        path.append((1 - (t - 1) / 1000, x))
    return path


@figure("02-1-加噪和去噪")
def _():
    s = Svg(880, 300)
    r = random.Random(11)
    noise = [r.gauss(0, 1) for _ in range(40)]
    clean = [1.5 * math.sin(i / 39 * 1.8 * math.pi - 0.3) for i in range(40)]
    s.line([(40, 34), (840, 34)], GREY, 1.8, arrow=True)
    s.text(440, 24, "加噪：公式是定死的，不用学", 14, INK, "middle", True)
    for k, t in enumerate((0, 250, 500, 1000)):
        a = ABAR[t - 1] if t else 1.0
        x0, mid = 20 + k * 215, 126
        s.rect(x0, 62, 195, 128, ORANGE_BG if t == 0 else BLUE_BG if t == 1000 else GREY_BG)
        pts = [(x0 + 12 + i * 4.4, mid - 21 * (math.sqrt(a) * clean[i] + math.sqrt(1 - a) * noise[i])) for i in range(40)]
        s.line(pts, LIGHT, 1)
        for x, y in pts:
            s.dot(x, y, 2.2, ORANGE if t == 0 else BLUE if t == 1000 else "#8B5CF6")
        s.text(x0 + 97, 212, f"第 {t} 步", 14, INK, "middle", True)
        s.text(x0 + 97, 233, f"数据 × {math.sqrt(a):.2f} + 噪声 × {math.sqrt(1 - a):.2f}", 13, GREY, "middle")
    s.line([(840, 262), (40, 262)], GREEN, 1.8, arrow=True)
    s.text(440, 286, "去噪：网络看着当前的样子，猜里面混了什么噪声，去掉一点，再来", 14, GREEN, "middle", True)
    return s


@figure("02-2-两种路线")
def _():
    s = Svg(880, 392)
    p = Plot(s, 60, 74, 300, 240, (0, 1.06), (0, 1.06), "噪声占多少", "数据占多少", [(0, "0"), (1, "1")], [(0, "0"), (1, "1")], "怎么把数据弄脏")
    p.curve([(math.sin(i / 60 * math.pi / 2), math.cos(i / 60 * math.pi / 2)) for i in range(61)], color=BLUE, width=2.6)
    p.curve([(0, 1), (1, 0)], color=GREEN, width=2.6)
    p.dot(0, 1, 6, ORANGE); p.dot(1, 0, 6, BLUE)
    x, y = p.at(0.76, 0.76); s.text(x - 2, y - 8, "Diffusion", 14, BLUE, bold=True)
    x, y = p.at(0.36, 0.5); s.text(x - 8, y + 26, "下一站：直线", 14, GREEN, "middle", True, halo=True)
    q = Plot(s, 480, 74, 360, 240, (0, 1), (-3, 3), "从噪声（左）走到动作（右），一共 1000 步", "动作的值", (), A_TICKS, "Diffusion：同一个起点，三次走的都不一样")
    for seed, color in ((1, "#818CF8"), (6, "#4338CA"), (2, "#A5B4FC")):
        q.curve(ddpm_path(0.4, random.Random(seed))[::4], color=color, width=1.3)
    q.dot(0, 0.4, 6, BLUE); q.dot(1, 1, 7, ORANGE); q.dot(1, -1, 7, ORANGE)
    s.text(60, 382, "右图按 DDPM 的公式和噪声表算，数据只有 −1 和 +1 两个点。抖，是因为每一步都加了一点新噪声。", 13, GREY)
    return s


# ---------- 第 4 站 Rectified Flow ----------

@figure("04-1-先走一遍再重新配对")
def _():
    s = Svg(880, 372)
    titles = ["第一轮：随机配对", "第一轮训完，走出来的路", "第二轮：按走出来的结果配对"]
    ends = {e: flow(e, 400)[-1][1] for e in NOISES}
    for k in range(3):
        p = Plot(s, 46 + k * 292, 74, 226, 216, (0, 1), (-2.2, 2.2), "生成时间 t", "", T_TICKS, A_TICKS if k == 0 else [(v, "") for v, _ in A_TICKS], titles[k])
        for e, a in zip(NOISES, TARGETS):
            if k == 0:
                p.curve([(0, e), (1, a)], color=LIGHT, width=1.4)
            elif k == 1:
                p.curve(flow(e, 400)[::8], color=GREEN, width=1.4)
            else:
                p.curve([(0, e), (1, ends[e])], color=GREEN, width=1.4)
            p.dot(0, e, 3.5, BLUE)
        for a in (1, -1):
            p.dot(1, a, 6, ORANGE if k < 2 else GREEN)
    s.text(46, 360, "三张图用的是同一批 12 个噪声。第二轮的终点不是数据里随便挑的，是第一轮的模型从这个噪声走到的地方。", 13, GREY)
    return s


# ---------- 第 5 站 模仿学习和动作块 ----------

@figure("05-1-误差越滚越大")
def _():
    s = Svg(880, 318)
    p = Plot(s, 40, 60, 560, 200, (0, 100), (-1.2, 5.2), "时间", "", title="")
    demo = [(i, 1.2 * math.sin(i / 100 * math.pi)) for i in range(101)]
    err, e, r = [], 0.0, random.Random(4)
    for i in range(101):
        err.append((i, demo[i][1] + e))
        e = e * 1.026 + 0.008 + 0.015 * r.gauss(0, 1)
    top = [p.at(a, b + 0.55) for a, b in demo]
    bot = [p.at(a, b - 0.55) for a, b in reversed(demo)]
    s.add('<path d="M' + " L".join(f"{n(x)} {n(y)}" for x, y in top + bot) + f' Z" fill="{ORANGE_BG}"/>')
    p.curve(demo, color=ORANGE, width=2.6)
    p.curve(err, color=GREEN, width=2.6)
    x, y = p.at(50, 1.2); s.text(x - 60, y + 52, "人示教过的地方", 14, ORANGE, "middle", True, halo=True)
    x, y = p.at(84, err[84][1]); s.text(x - 14, y - 6, "模型走的", 14, GREEN, "end", True, halo=True)
    s.box(632, 66, 236, 64, "开头差一点点", "画面还和示教里的差不多")
    s.box(632, 150, 236, 64, "画面开始没见过", "猜得更不准，偏得更多")
    s.box(632, 234, 236, 48, "越偏越不准，越不准越偏", size=14)
    s.line([(750, 130), (750, 148)], arrow=True)
    s.line([(750, 214), (750, 232)], arrow=True)
    s.text(40, 310, "示意图。", 13, GREY)
    return s


@figure("05-2-动作块")
def _():
    s = Svg(880, 286)
    x0, dx, y0 = 124, 7.2, 64
    for k in range(3):
        y = y0 + k * 56
        start = k * 25
        s.text(112, y + 17, f"第 {k + 1} 块", 14, INK, "end", True)
        for i in range(50):
            step = start + i
            if step >= 100:
                break
            x = x0 + step * dx
            s.rect(x, y, dx - 1.2, 24, GREEN if i < 25 else "#D1FAE5")
        s.line([(x0 + start * dx, 40), (x0 + start * dx, y - 3)], GREY, 1.2, "4 3", arrow=True)
        s.text(x0 + start * dx, 30, "看画面" if k else "看一次画面", 13, GREY, "middle")
    s.line([(x0, 236), (x0 + 100 * dx, 236)], GREY, 1.6, arrow=True)
    for step in (0, 25, 50, 75, 100):
        s.text(x0 + step * dx, 256, str(step), 13, GREY, "middle")
    s.text(x0 + 88 * dx, 222, "控制步", 13, GREY, "middle")
    s.rect(124, 270, 14, 12, GREEN); s.text(144, 281, "真的执行了的 25 步", 13, GREY)
    s.rect(300, 270, 14, 12, "#D1FAE5"); s.text(320, 281, "预测了、没执行的 25 步（新的一块来了就丢掉）", 13, GREY)
    return s


# ---------- 第 6 站 Transformer ----------

@figure("06-1-一次注意力")
def _():
    s = Svg(880, 330)
    w = [0.401, 0.198, 0.401]
    names = [("A", "K = (1, 0)", "V = (10, 0)"), ("B", "K = (0, 1)", "V = (0, 10)"), ("C", "K = (1, 1)", "V = (5, 5)")]
    for i, (name, key, val) in enumerate(names):
        y = 40 + i * 92
        s.line([(170, 164), (330, y + 34)], GREEN, 1 + 8 * w[i], opacity=0.55)
        s.line([(510, y + 34), (690, 164)], GREEN, 1 + 8 * w[i], opacity=0.55)
        s.box(330, y, 180, 68, f"token {name}", f"{key}　{val}", ORANGE_BG)
        s.text(252, [84, 158, 252][i], f"{w[i]:.2f}", 15, GREEN, "middle", True, halo=True)
    s.box(20, 124, 150, 80, "在问的 token", "Q = (1, 0)", BLUE_BG)
    s.box(690, 124, 170, 80, "它拿到的结果", "(6.0, 4.0)", GREEN_BG)
    s.text(252, 314, "Q 和每个 K 比，得到权重", 13, GREY, "middle")
    s.text(600, 314, "按权重把 V 加起来", 13, GREY, "middle")
    return s


@figure("06-2-图片变成token")
def _():
    s = Svg(880, 300)
    r = random.Random(2)
    for gy in range(16):
        for gx in range(16):
            d = math.hypot(gx - 9, gy - 8)
            c = "#FDBA74" if d < 3.2 else ("#E5E7EB" if gy > 10 else "#F3F4F6")
            s.rect(24 + gx * 11, 46 + gy * 11, 10, 10, c)
    s.text(112, 32, "一张 224×224 的图", 14, INK, "middle", True)
    s.text(112, 246, "切成 16×16 = 256 小块", 13, GREY, "middle")
    s.line([(214, 134), (252, 134)], arrow=True)
    s.box(254, 100, 120, 68, "图像编码器", "加一层投影", GREEN_BG)
    s.line([(374, 134), (412, 134)], arrow=True)
    x = 420
    s.rect(x, 74, 300, 120, ORANGE_BG, stroke="#FDBA74")
    s.rect(x + 300, 74, 70, 120, BLUE_BG, stroke="#A5B4FC")
    for i in range(1, 30):
        s.line([(x + i * 10, 74), (x + i * 10, 194)], "#FED7AA", 0.8)
    for i in range(1, 7):
        s.line([(x + 300 + i * 10, 74), (x + 300 + i * 10, 194)], "#C7D2FE", 0.8)
    s.text(x + 150, 140, "三路相机，3×256 = 768 个", 14, ORANGE, "middle", True, halo=True)
    s.text(x + 335, 140, "文字", 14, BLUE, "middle", True, halo=True)
    s.line([(x, 222), (x + 370, 222)], GREY, 1.4, arrow=True)
    s.text(x + 185, 244, "有多少个 token（个数）", 13, INK, "middle", True)
    s.line([(x + 392, 194), (x + 392, 74)], GREY, 1.4, arrow=True)
    s.add(f'<text transform="translate({x + 414} 134) rotate(-90)" font-size="13" fill="{INK}" text-anchor="middle" font-weight="700">每个多宽：2048</text>')
    s.text(24, 284, "这两个数各管各的：多一路相机，个数变多，宽度不变。示意图，格子没有按真实数量画。", 13, GREY)
    return s


# ---------- 第 7 站 π0 ----------

@figure("07-1-两套参数一起看")
def _():
    s = Svg(880, 392)
    s.box(10, 30, 150, 56, "三路相机", "图像编码器 → 768 个")
    s.box(10, 100, 150, 56, "一句指令", "几十个 token")
    s.box(10, 226, 150, 56, "关节状态", "1 个 token")
    s.box(10, 296, 150, 56, "带噪的动作块", "50 个 token", BLUE_BG)
    s.line([(160, 58), (228, 76)], arrow=True)
    s.line([(160, 128), (228, 110)], arrow=True)
    s.line([(160, 254), (228, 272)], arrow=True)
    s.line([(160, 324), (228, 306)], arrow=True)
    s.box(230, 44, 330, 98, "大模型", ["PaliGemma，约 30 亿参数，宽 2048", "一轮推理只跑 1 遍"])
    s.box(230, 240, 330, 98, "动作专家", ["从头训，约 3 亿参数，宽 1024", "一轮推理跑 10 遍"], GREEN_BG)
    s.line([(395, 142), (395, 238)], ORANGE, 2.4, arrow=True)
    s.text(408, 182, "每一层都把 K、V 给动作专家看", 14, ORANGE, bold=True)
    s.text(408, 204, "反过来不行，所以只用算一次、存着", 13, GREY)
    s.line([(560, 289), (618, 289)], arrow=True)
    s.box(620, 258, 110, 62, "速度 v", "50 步各一个", GREEN_BG)
    s.line([(730, 289), (768, 289)], arrow=True)
    s.box(770, 258, 102, 62, "走一小步", "改动作块")
    s.line([(821, 320), (821, 374), (85, 374), (85, 354)], GREEN, 1.8, "6 4", arrow=True)
    s.text(470, 366, "重复 10 次，第 10 次的动作块拿去执行", 13, GREEN, "middle", halo=True)
    return s


@figure("07-2-谁能看谁")
def _():
    s = Svg(880, 340)
    x0, y0 = 190, 72
    w, h = [220, 60, 130], [112, 36, 78]
    names = ["图和指令", "状态", "动作块"]
    ok = [[1, 0, 0], [1, 1, 0], [1, 1, 1]]
    s.text(x0 + 205, 26, "被看的", 14, INK, "middle", True)
    s.text(x0 - 22, 60, "在看的", 14, INK, "end", True)
    y = y0
    for i in range(3):
        x = x0
        s.text(x0 - 22, y + h[i] / 2 + 5, names[i], 14, INK, "end")
        for j in range(3):
            if i == 0:
                s.text(x + w[j] / 2, 60, names[j], 14, INK, "middle")
            cached = ok[i][j] and j == 0
            s.rect(x, y, w[j] - 3, h[i] - 3, ("#FED7AA" if cached else "#A7F3D0") if ok[i][j] else GREY_BG, stroke=FAINT)
            s.text(x + w[j] / 2 - 1, y + h[i] / 2 + 4, "能看" if ok[i][j] else "看不到", 13, INK if ok[i][j] else LIGHT, "middle")
            x += w[j]
        y += h[i]
    s.rect(640, 78, 16, 16, "#FED7AA"); s.text(664, 91, "图和指令的 K、V：", 14)
    s.text(664, 112, "10 步里不变，存一份反复用", 13, GREY)
    s.rect(640, 136, 16, 16, "#A7F3D0"); s.text(664, 149, "动作块里的 50 步：", 14)
    s.text(664, 170, "互相都能看，第 1 步也能看第 50 步", 13, GREY)
    s.rect(640, 194, 16, 16, GREY_BG, stroke=LIGHT); s.text(664, 207, "图和指令看不到动作：", 14)
    s.text(664, 228, "动作怎么变，它们都不受影响", 13, GREY)
    s.text(190, 330, "示意图，格子的大小没有按真实的 token 数画。", 13, GREY)
    return s


# ---------- 第 8 站 FAST 和 π0.5 ----------

def dct(x):
    m = len(x)
    return [math.sqrt((1 if k == 0 else 2) / m) * sum(v * math.cos(math.pi * (2 * i + 1) * k / (2 * m)) for i, v in enumerate(x)) for k in range(m)]


def idct(c):
    m = len(c)
    return [sum(math.sqrt((1 if k == 0 else 2) / m) * c[k] * math.cos(math.pi * (2 * i + 1) * k / (2 * m)) for k in range(m)) for i in range(m)]


def smooth(a, b, u):
    """从 a 平滑走到 b，u 从 0 到 1。"""
    u = min(1, max(0, u))
    return a + (b - a) * (10 * u ** 3 - 15 * u ** 4 + 6 * u ** 5)


@figure("08-1-一段动作压成几个整数")
def _():
    s = Svg(880, 340)
    x = [smooth(-0.55, 0.6, (i - 4) / 34) + 0.04 * math.sin(i / 49 * 9) for i in range(50)]
    q = [round(v * 10) for v in dct(x)]
    back = idct([v / 10 for v in q])
    p = Plot(s, 52, 70, 230, 190, (0, 49), (-0.8, 0.8), "第几步", "", [(0, "1"), (49, "50")], [(-0.5, "−0.5"), (0, "0"), (0.5, "0.5")], "一个关节的 50 步")
    for i, v in enumerate(x):
        p.dot(i, v, 2.6, ORANGE)
    b = Plot(s, 346, 70, 230, 190, (-1, 50), (-36, 12), "从慢变化到快变化", "", (), [(-30, "−30"), (0, "0"), (10, "10")], "变换、乘 10、取整")
    for k, v in enumerate(q):
        (x1, y1), (x2, y2) = b.at(k, 0), b.at(k, v)
        if v:
            s.rect(x1 - 2, min(y1, y2), 4, abs(y2 - y1), GREEN)
        else:
            s.dot(x1, y1, 1.4, LIGHT)
    s.text(b.at(8, 0)[0], b.at(0, -14)[1], "只有 " + str(sum(1 for v in q if v)) + " 个不是 0：", 14, GREEN, bold=True)
    s.text(b.at(8, 0)[0], b.at(0, -14)[1] + 22, "，".join(str(v).replace("-", "−") for v in q if v), 14, GREEN)
    r = Plot(s, 640, 70, 230, 190, (0, 49), (-0.8, 0.8), "第几步", "", [(0, "1"), (49, "50")], [(v, "") for v in (-0.5, 0, 0.5)], "再变回来")
    for i, v in enumerate(x):
        r.dot(i, v, 2.6, "#FDBA74")
    r.curve(list(enumerate(back)), color=GREEN, width=2)
    err = max(abs(a - c) for a, c in zip(x, back))
    s.text(52, 330, f"按 FAST 论文的做法算的：正交的 DCT，乘 10，四舍五入。变回来以后最多差 {err:.3f}（动作的范围是 −1 到 1）。", 13, GREY)
    return s


@figure("08-2-先说要做什么再动手")
def _():
    s = Svg(880, 300)
    s.box(10, 40, 160, 76, "总任务", "「把厨房收拾干净」")
    s.box(10, 176, 160, 76, "现在的画面")
    s.line([(170, 78), (238, 88)], arrow=True)
    s.line([(170, 204), (205, 204), (205, 112), (238, 112)], arrow=True)
    s.box(240, 62, 180, 76, "模型：先想", "像写文字一样写出来", GREEN_BG)
    s.line([(420, 100), (466, 100)], arrow=True)
    s.box(468, 62, 170, 76, "眼前这一小步", "「拿起盘子」", GREEN_BG)
    s.line([(553, 138), (553, 182)], arrow=True)
    s.line([(170, 226), (466, 226)], arrow=True)
    s.box(468, 184, 170, 84, "同一个模型：再动手", ["动作专家", "Flow Matching 10 步"], GREEN_BG)
    s.line([(638, 226), (690, 226)], arrow=True)
    s.box(692, 192, 176, 68, "50 步动作", "50 Hz 下是 1 秒", GREEN_BG)
    s.text(660, 92, "不用每次都想，", 13, GREY)
    s.text(660, 112, "比出动作的次数少", 13, GREY)
    s.text(240, 292, "出动作时只看「拿起盘子」，不再看总任务。", 13, GREY)
    return s


# ---------- 第 9 站 RTC ----------

def rtc_weight(i, horizon, delay, execute):
    """RTC 论文的软掩码：前面冻住，中间越往后越松，最后全新。"""
    if i < delay:
        return 1.0
    if i >= horizon - execute:
        return 0.0
    c = (horizon - execute - i) / (horizon - execute - delay + 1)
    return c * (math.exp(c) - 1) / (math.e - 1)


@figure("09-1-三种接法")
def _():
    s = Svg(880, 352)
    old = lambda t: smooth(0.15, 0.95, t / 46)
    other = lambda t, gap=0.26: old(t) - gap + (gap + 0.04) * smooth(0, 1, (t - 34) / 26)
    titles = ["停下来等", "边走边算，算完直接切", "边走边算，前面对齐（RTC）"]
    for k in range(3):
        p = Plot(s, 40 + k * 290, 72, 250, 190, (0, 60), (0, 1.15), "时间", "", (), (), titles[k])
        a, b = (25, 31) if k == 0 else (19, 25)
        (x1, _), (x2, _) = p.at(a, 0), p.at(b, 0)
        s.rect(x1, 72, x2 - x1, 190, "#F3F4F6")
        s.text((x1 + x2) / 2, 254, "在算", 13, GREY, "middle", halo=True)
        p.curve([(t, old(t)) for t in range(26)], color=GREEN, width=2.6)
        if k == 0:
            p.curve([(25, old(25)), (31, old(25))], color=RED, width=2.6)
            p.curve([(t, old(t - 6)) for t in range(31, 61)], color="#0E7490", width=2.6)
            x, y = p.at(28, old(25)); s.text(x + 8, y + 26, "停住了", 14, RED, "start", True, halo=True)
        else:
            p.curve([(t, old(t)) for t in range(25, 46)], color="#A7F3D0", width=1.6, dash="4 3")
            if k == 1:
                p.curve([(25, old(25)), (25, other(25))], color=RED, width=2.6)
                p.curve([(t, other(t)) for t in range(25, 61)], color="#0E7490", width=2.6)
                x, y = p.at(25, other(25)); s.text(x + 12, y + 22, "猛地跳一下", 14, RED, "start", True, halo=True)
            else:
                new = lambda t: (lambda w: w * old(t) + (1 - w) * other(t, 0.17))(smooth(1, 0, (t - 25) / 34))
                p.curve([(t, new(t)) for t in range(25, 61)], color="#0E7490", width=2.6)
                x, y = p.at(40, new(40)); s.text(x - 2, y + 34, "接上再慢慢拐", 14, "#0E7490", "middle", True, halo=True)
    s.rect(40, 326, 22, 4, GREEN); s.text(70, 333, "旧的一块", 13, GREY)
    s.rect(160, 326, 22, 4, "#0E7490"); s.text(190, 333, "新的一块", 13, GREY)
    s.rect(280, 326, 22, 4, "#A7F3D0"); s.text(310, 333, "旧的一块里没执行的部分", 13, GREY)
    s.text(500, 333, "示意图，纵轴是某个关节的位置。", 13, GREY)
    return s


@figure("09-2-新的一块要听旧的多少")
def _():
    s = Svg(880, 300)
    p = Plot(s, 60, 50, 790, 170, (-0.6, 49.6), (0, 1.1), "新的一块里的第几步（从 0 数）", "", [(i, str(i)) for i in (0, 6, 25, 49)], [(0, "0"), (0.5, "0.5"), (1, "1")])
    for i in range(50):
        w = rtc_weight(i, 50, 6, 25)
        (x, y), (_, base) = p.at(i, w), p.at(i, 0)
        s.rect(x - 6, y, 12, max(base - y, 1.2), "#0E7490" if i < 6 else "#67B7C9" if i < 25 else FAINT)
    s.text(p.at(2.5, 0)[0], 40, "0–5 冻住", 14, "#0E7490", "middle", True)
    s.text(p.at(15.5, 0)[0], 100, "6–24 越往后越松", 14, "#0E7490", "middle", True)
    s.text(p.at(37, 0)[0], 190, "25–49 旧的一块里没有，全新生成", 14, GREY, "middle", True)
    s.text(60, 290, "竖着是听旧的多少，按 RTC 论文的公式算：一块 50 步，算的时候走掉 6 步，每块执行 25 步。", 13, GREY)
    return s


# ---------- 第 10 站 价值和优势 ----------

@figure("10-1-同一个开头平均值多少")
def _():
    s = Svg(880, 318)
    ends = [("20 步，成功", "−20", 1), ("30 步，成功", "−30", 1), ("40 步，成功", "−40", 1), ("走了 30 步，失败", "−30 − 80 = −110", 0)]
    for i, (name, ret, good) in enumerate(ends):
        y = 20 + i * 66
        mid = y + 25
        s.line([(170, 144), (230, 144 + (mid - 144) * 0.55), (300, mid), (358, mid)], GREEN if good else RED, 2, arrow=True)
        s.box(360, y, 250, 50, name, None, GREEN_BG if good else "#FEF2F2", edge=None if good else "#FCA5A5", size=14)
        s.text(630, mid + 5, "回报 " + ret, 15, INK)
    s.box(10, 102, 160, 84, "同一个开头", "画面几乎一样")
    s.line([(10, 284), (870, 284)], FAINT, 1)
    s.text(10, 308, "价值 V = 四次的平均 = (−20 − 30 − 40 − 110) ÷ 4 = −50", 15, INK, bold=True)
    return s


@figure("10-2-优势是和平均比")
def _():
    s = Svg(880, 270)
    s.box(10, 92, 170, 76, "现在", "V = −50")
    for k, (name, v, adv, note, color, bg) in enumerate([("动作甲：对准了", "V = −35", "A = −5 − 35 + 50 = +10", "比平时好", GREEN, GREEN_BG),
                                                          ("动作乙：碰歪了", "V = −60", "A = −5 − 60 + 50 = −15", "比平时差", RED, "#FEF2F2")]):
        y = 20 + k * 136
        s.line([(180, 130), (238, y + 38), (388, y + 38)], color, 2, arrow=True)
        s.text(300, y + 28, "走 5 步，扣 5", 13, GREY, "middle")
        s.box(390, y, 170, 76, name, v, bg, edge=None if k == 0 else "#FCA5A5", size=14)
        s.text(590, y + 34, adv, 16, color, bold=True)
        s.text(590, y + 58, note, 13, GREY)
    s.text(10, 262, "优势 = 这几步真的拿了多少（扣分就是负的）+ 到了以后还值多少 − 原来值多少。", 13, GREY)
    return s


# ---------- 第 11 站 RECAP ----------

@figure("11-1-一圈怎么转")
def _():
    s = Svg(880, 324)
    s.box(10, 24, 200, 92, "1 让模型上机做", ["每条标成功或失败", "人可以中途接管"])
    s.box(330, 24, 220, 92, "2 训一个价值模型", ["用到现在为止的所有数据", "看画面，估还要多久成功"], GREEN_BG)
    s.box(670, 24, 200, 92, "3 给每一步打标签", ["优势高的：好", "其他：不算好"])
    s.box(670, 206, 200, 92, "4 带着标签训动作模型", ["好的坏的都学", "标签写在指令后面"], GREEN_BG)
    s.box(330, 206, 220, 92, "5 上机时永远写「好」", ["Advantage: positive"])
    s.line([(210, 70), (328, 70)], arrow=True)
    s.line([(550, 70), (668, 70)], arrow=True)
    s.line([(770, 116), (770, 204)], arrow=True)
    s.line([(670, 252), (552, 252)], arrow=True)
    s.line([(330, 252), (110, 252), (110, 118)], arrow=True)
    s.text(122, 190, "数据越攒越多，", 13, GREY)
    s.text(122, 210, "再转一圈", 13, GREY)
    s.box(10, 270, 230, 44, "最开始：用示教训出第一版", None, ORANGE_BG, size=14)
    s.line([(50, 270), (50, 118)], ORANGE, 1.8, arrow=True)
    return s


@figure("11-2-一条数据里每一步的标签")
def _():
    s = Svg(880, 356)
    knots = [(0, -0.62), (90, -0.40), (130, -0.66), (185, -0.68), (230, -0.36), (360, 0.0)]

    def value(t):
        for (a, va), (b, vb) in zip(knots, knots[1:]):
            if t <= b:
                return va + (vb - va) * (0.5 - 0.5 * math.cos(math.pi * (t - a) / (b - a)))
        return 0.0
    look, longest = 50, 500
    adv = [-(min(t + look, 360) - t) / longest + value(min(t + look, 360)) - value(t) for t in range(360)]
    cut = sorted(adv)[int(0.6 * len(adv))]
    p = Plot(s, 70, 46, 780, 190, (0, 360), (-0.8, 0.05), "", "价值模型说：离成功还有多远", (), [(-0.75, "−0.75"), (-0.5, "−0.5"), (-0.25, "−0.25"), (0, "0")])
    (x1, _), (x2, _) = p.at(185, 0), p.at(230, 0)
    s.rect(x1, 46, x2 - x1, 190, ORANGE_BG)
    p.curve([(t, value(t)) for t in range(0, 361, 3)], color=GREEN, width=2.8)
    x, y = p.at(108, value(108)); s.text(x + 12, y - 8, "工件滑了", 14, RED, bold=True, halo=True)
    s.text((x1 + x2) / 2, 64, "人接管", 14, ORANGE, "middle", True, halo=True)
    x, y = p.at(318, value(318)); s.text(x - 8, y - 14, "完成", 14, GREEN, "end", True, halo=True)
    for t in range(360):
        color = ORANGE if 185 <= t < 230 else "#10B981" if adv[t] > cut else "#D1D5DB"
        s.rect(p.at(t, 0)[0], 252, 780 / 360 + 0.4, 26, color)
    s.text(60, 270, "标签", 14, INK, "end", True)
    s.rect(70, 300, 14, 12, "#10B981"); s.text(92, 311, "好：往后 50 步，比平时进展快", 13, GREY)
    s.rect(330, 300, 14, 12, "#D1D5DB"); s.text(352, 311, "不算好", 13, GREY)
    s.rect(430, 300, 14, 12, ORANGE); s.text(452, 311, "人接管的，一律当作好", 13, GREY)
    s.text(70, 344, "曲线是编的，标签按论文的公式从曲线算出来：往后看 50 步，最高的四成标好。这一条最后成功了，里面照样有不算好的。", 13, GREY)
    return s


# ---------- 第 12 站 RLT ----------

@figure("12-1-大模型不动小网络练最难的一段")
def _():
    s = Svg(880, 344)
    s.box(10, 70, 120, 64, "画面、指令")
    s.line([(130, 102), (168, 102)], arrow=True)
    s.box(170, 52, 150, 100, "VLA 大模型", ["已经会做个大概", "冻住，不再训"])
    s.line([(320, 76), (378, 62)], arrow=True)
    s.line([(320, 128), (378, 150)], arrow=True)
    s.box(380, 30, 170, 62, "参考动作", "50 步里取前 10 步", GREEN_BG)
    s.box(380, 120, 170, 62, "中间特征", "几百个向量")
    s.line([(465, 182), (465, 220)], arrow=True)
    s.box(380, 222, 170, 62, "RL Token", "压成 1 个向量")
    s.line([(550, 61), (628, 108)], arrow=True)
    s.line([(550, 253), (628, 152)], arrow=True)
    s.box(170, 222, 150, 62, "关节状态")
    s.line([(245, 284), (245, 322), (600, 322), (600, 176), (628, 160)], LIGHT, 1.4, arrow=True)
    s.box(630, 88, 110, 88, "Actor", ["小网络", "在真机上训"], GREEN_BG)
    s.line([(740, 132), (770, 132)], arrow=True)
    s.box(772, 98, 100, 68, "10 步动作", "真的执行", GREEN_BG)
    s.box(640, 238, 232, 62, "Critic：打分", "只在训练时有，教 Actor 改", "#fff", dash=True)
    s.line([(685, 238), (685, 178)], LIGHT, 1.6, "5 4", arrow=True)
    s.line([(822, 166), (822, 236)], LIGHT, 1.6, "5 4", arrow=True)
    return s


@figure("12-2-分数往前传")
def _():
    s = Svg(880, 238)
    disc = 0.99 ** 10
    for i in range(4):
        x = 10 + i * 196
        s.box(x, 60, 160, 76, f"第 {i + 1} 包", ["10 步动作"], GREY_BG)
        s.text(x + 80, 38, f"{disc ** (3 - i):.3f}", 17, GREEN, "middle", True)
        if i < 3:
            s.line([(x + 160, 98), (x + 194, 98)], arrow=True)
            s.line([(x + 250, 46), (x + 120, 46)], GREEN, 1.6, arrow=True)
            s.text(x + 185, 38, "×0.904", 13, GREY, "middle")
    s.line([(758, 98), (784, 98)], arrow=True)
    s.box(786, 66, 86, 64, "成功", "奖励 1", GREEN_BG)
    s.text(10, 176, "前三包的奖励都是 0，分数全靠从后面传过来。", 14, INK)
    s.text(10, 204, "折扣每步 0.99，一包 10 步，所以一包打 0.99¹⁰ ≈ 0.904 折。0.99 是举例，论文没给；包里面的折扣省掉了。", 13, GREY)
    return s


def main():
    want = sys.argv[1:]
    for name, draw in FIGS.items():
        if not want or any(name.startswith(w) for w in want):
            draw().save(HERE / f"{name}.svg")
            print(name)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
