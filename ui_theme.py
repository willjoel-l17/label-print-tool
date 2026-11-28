# -*- coding: utf-8 -*-
"""Pixel Arcade 视觉资源生成器（PICO-8 街机版 · 对齐设计模板 12）。

全部参数取自 12_PixelArcade_像素街机8Bit.html：
纯黑底 #000000 + 顶部径向渐晕 #0d0b1f、PICO-8 色板、6px 阶梯缺口面板
（无描边）、按钮 = 内斜面 ±4px + 6px 硬黑阴影（hover 提亮 / 按下位移
4px）、1px 稀疏星点、CRT 扫描线 rgba(0,0,0,.28)·每 3px·半透明。
tkinter 没有 clip-path / box-shadow，位图全部在这里用 PIL 预渲染；
按钮的字由 PIL 用中文字体直接画（PIL 不做字体回退）。
"""
from __future__ import annotations

import random

from PIL import Image, ImageDraw, ImageFont

# ---- PICO-8 调色板（模板 :root 原值）----
BG = (0, 0, 0)            # --bg      纯黑
BG2 = (13, 11, 31)        # --bg-2    #0d0b1f 渐晕亮端 / 顶栏底
PANEL = (29, 43, 83)      # --panel   #1d2b53 深蓝面板
PANEL2 = (35, 59, 107)    # --panel-2 #233b6b
RED = (255, 0, 77)        # --red     #ff004d
ORANGE = (255, 163, 0)    # --orange  #ffa300
YELLOW = (255, 236, 39)   # --yellow  #ffec27
GREEN = (0, 228, 54)      # --green   #00e436
BLUE = (41, 173, 255)     # --blue    #29adff
INDIGO = (131, 118, 156)  # --indigo  #83769c
PURPLE = (255, 119, 168)  # --purple  #ff77a8
WHITE = (255, 241, 232)   # --white   #fff1e8
DIM = (90, 106, 148)      # --dim     #5a6a94

PX = 4        # --px    像素单元
NOTCH = 6     # --notch 阶梯缺口
SHADOW = 3    # 按钮硬阴影（模板 6px 偏大，缩到 3px）
BEVEL = 2     # 内斜面（模板 ±4px 偏大，缩到 ±2px）

# PIL 不做字体回退：含中文必须显式用中文字体，否则全是方块
_FONTS = {
    "cn": r"C:\Windows\Fonts\msyh.ttc",
    "mono": r"C:\Windows\Fonts\consola.ttf",
}


def load_font(text: str, size: int) -> ImageFont.FreeTypeFont:
    path = _FONTS["mono"] if text.isascii() else _FONTS["cn"]
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def rgb(color) -> tuple:
    """接受 (r,g,b) 或 '#rrggbb'。"""
    if isinstance(color, str):
        h = color.lstrip("#")
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    return tuple(color[:3])


def hx(rgb_) -> str:
    return "#%02x%02x%02x" % rgb(rgb_)[:3]


def dim(color, k: float):
    return tuple(min(255, int(c * k)) for c in rgb(color)[:3])


def mix(c1, c2, t: float):
    return tuple(int(a + (b - a) * t) for a, b in zip(rgb(c1)[:3], rgb(c2)[:3]))


def starfield(w: int, h: int) -> Image.Image:
    """模板背景：纯黑 + 顶部中央径向渐晕（BG2→BG 70% 处衰减完）+ 稀疏星点。

    渐晕按 PX 网格量化（保像素感）；星点 = 模板 canvas 参数：
    1px 为主（15% 概率 3px），白/黄/蓝/绿，透明度 0.25~0.75。
    """
    w, h = max(w, 2), max(h, 2)
    sw, sh = w // PX + 1, h // PX + 1
    small = Image.new("RGB", (sw, sh))
    cx, maxd = w / 2, w * 1.2
    for sy in range(sh):
        y2 = (sy * PX) ** 2
        for sx in range(sw):
            d = ((sx * PX - cx) ** 2 + y2) ** 0.5 / maxd
            small.putpixel((sx, sy), mix(BG2, BG, min(1.0, d / 0.7)))
    img = small.resize((w, h), Image.NEAREST)

    draw = ImageDraw.Draw(img)
    rnd = random.Random(1987)
    cols = (WHITE, YELLOW, BLUE, GREEN)
    for _ in range(max(70, w * h // 11000)):
        x, y = rnd.randrange(w), rnd.randrange(h)
        sz = 3 if rnd.random() < 0.15 else 1
        draw.rectangle((x, y, x + sz - 1, y + sz - 1),
                       fill=mix(BG, rnd.choice(cols), rnd.uniform(0.25, 0.75)))
    return img


def _notch(img: Image.Image) -> None:
    """四角抠掉 NOTCH×NOTCH 的阶梯缺口（clip-path 模拟）。"""
    w, h = img.size
    n = NOTCH
    for cx, cy in ((0, 0), (w - n, 0), (0, h - n), (w - n, h - n)):
        img.paste((0, 0, 0, 0), (cx, cy, cx + n, cy + n))


def panel_with_head(w: int, h: int, color=PANEL, head: int = 26,
                    head_color=None, scan_alpha: int = 36) -> Image.Image:
    """模板 .panel：纯色底 + 更亮一档的标题带 + 黑色分隔线 + 6px 缺口角。"""
    w, h = max(w, 8), max(h, 8)
    img = Image.new("RGBA", (w, h), rgb(color) + (255,))
    draw = ImageDraw.Draw(img)
    hc = rgb(head_color) if head_color else PANEL2
    draw.rectangle((0, 0, w, head), fill=hc + (255,))
    draw.rectangle((0, head, w, head + 1), fill=(0, 0, 0, 255))
    _notch(img)
    if scan_alpha:
        img.alpha_composite(crt(w, h, scan_alpha))
    return img


def topbar(w: int, h: int, scan_alpha: int = 36) -> Image.Image:
    """模板 .nav：BG2 底 + 底部 4px PANEL 边。"""
    w, h = max(w, 8), max(h, 8)
    img = Image.new("RGBA", (w, h), BG2 + (255,))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, h - PX, w, h), fill=PANEL + (255,))
    if scan_alpha:
        img.alpha_composite(crt(w, h, scan_alpha))
    return img


def bottombar(w: int, h: int, scan_alpha: int = 36) -> Image.Image:
    """底部状态条：BG2 底 + 顶部 4px PANEL 边。"""
    w, h = max(w, 8), max(h, 8)
    img = Image.new("RGBA", (w, h), BG2 + (255,))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, w, PX), fill=PANEL + (255,))
    if scan_alpha:
        img.alpha_composite(crt(w, h, scan_alpha))
    return img


def button(w: int, h: int, color=BLUE, state: str = "normal",
           text: str = "", fg=BG, font=None) -> Image.Image:
    """模板 .btn：纯色底 + 内斜面（左上高光/右下暗边）+ 硬阴影。

    幅度比模板收敛：内斜面 ±2px、硬阴影 3px（原版 6px 错位感太重）。
    位图尺寸 (w+SHADOW, h+SHADOW)；hover 提亮 12%；pressed 按钮位移
    (2,2)，阴影只露 1px。
    """
    w, h = max(w, 6), max(h, 6)
    S = SHADOW
    img = Image.new("RGBA", (w + S, h + S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    fill = mix(color, (255, 255, 255), 0.12) if state == "hover" else rgb(color)
    ox = oy = BEVEL if state == "pressed" else 0
    draw.rectangle((S, S, S + w - 1, S + h - 1), fill=(0, 0, 0, 255))  # 硬阴影
    x1, y1 = ox + w - 1, oy + h - 1
    draw.rectangle((ox, oy, x1, y1), fill=rgb(fill) + (255,))
    hl = mix(fill, (255, 255, 255), 0.35) + (255,)   # inset 4px 4px 白
    sh = mix(fill, (0, 0, 0), 0.35) + (255,)         # inset -4px -4px 黑
    draw.rectangle((ox, oy, x1, oy + BEVEL - 1), fill=hl)
    draw.rectangle((ox, oy, ox + BEVEL - 1, y1), fill=hl)
    draw.rectangle((ox, y1 - BEVEL + 1, x1, y1), fill=sh)
    draw.rectangle((x1 - BEVEL + 1, oy, x1, y1), fill=sh)
    if text and font is not None:
        ty = (oy + oy + h) // 2 + 1
        draw.text(((ox + ox + w) // 2, ty), text, font=font,
                  fill=rgb(fg) + (255,), anchor="mm")
    return img


def crt(w: int, h: int, alpha: int = 36) -> Image.Image:
    """模板 .crt：每 3px 一条 1px 暗线（.28 × 半透明 ≈ alpha 36）。"""
    w, h = max(w, 2), max(h, 2)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for y in range(0, h, 3):
        draw.line([(0, y), (w, y)], fill=(0, 0, 0, alpha))
    return img
