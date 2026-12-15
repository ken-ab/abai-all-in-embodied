"""字幕文字的共用规则：怎么算字数、哪里不能断、比对前去掉什么。转写、粗剪、合成、自检都用这一份。"""
from __future__ import annotations

import re

PUNCTUATION = "，。！？；：、﹑﹐﹒﹔﹕﹖﹗,.!?;:…"
CLOSING = PUNCTUATION + "）」』”’》%％) "
LETTER = r"[A-Za-z0-9Ͱ-Ͽ]"  # 希腊字母也算，π0.5 是一个词


def length(text):
    """一行多少个字，按显示宽度算：汉字和全角标点 1 个，英文、数字约半个，空格不算。"""
    return round(sum(1 if ord(c) > 0x2000 else 0.5 if c.islower() else 0.6 for c in text if not c.isspace()), 1)


def glued(left, right):
    """这两段挨着时不能拆开：英文单词、型号、小数、百分数；标点不放行首。"""
    if not left or not right:
        return True
    if right[0] in CLOSING and not right[0].isspace():
        return True
    if left[-1].isspace() or right[0].isspace():
        return False
    if re.search(LETTER + r"$", left) and re.match(LETTER, right):
        return True
    return bool(re.search(r"\d\.$", left) and right[0].isdigit())


def wrap(text, limit):
    """一条字幕太长时折成两行，尽量对半，不拆单词和小数。返回一到两行。"""
    if length(text) <= limit:
        return [text]
    spots = [i for i in range(1, len(text)) if not glued(text[:i], text[i:]) and min(length(text[:i]), length(text[i:])) >= 3]
    if not spots:
        return [text]
    cut = min(spots, key=lambda i: abs(length(text[:i]) - length(text) / 2))
    return [text[:cut].rstrip(), text[cut:].lstrip()]


def plain_positions(text):
    """比对用的写法：小写，去掉空格和标点，小数点留着。返回 (文字, 每个字在原文里的位置)。"""
    chars, positions = [], []
    for i, char in enumerate(text):
        decimal = char == "." and 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit()
        if decimal or not (char.isspace() or char in PUNCTUATION or char in "「」『』“”‘’\"'()（）《》-—·~～"):
            chars.append(char.lower())
            positions.append(i)
    return "".join(chars), positions


def plain(text):
    return plain_positions(text)[0]
