# -*- coding: utf-8 -*-
"""label_print 的图形界面：选文件 → 填尺寸 → 出 PDF / 直接打印。

视觉走 Pixel Arcade / 8-Bit（对齐设计模板 12）：纯黑底 + 渐晕、PICO-8
色板、6px 阶梯缺口面板、内斜面 + 硬阴影按钮、CRT 扫描线。tkinter 没有
clip-path / box-shadow，面板与按钮底图全部由 ui_theme 用 PIL 预渲染；
按钮的字由 PIL 直接画进位图，位置才精确。

双击「标签打印.bat」或运行 `python label_print.py --gui` 打开。
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
from pathlib import Path
import tkinter as tk
from tkinter import DoubleVar, StringVar, Tk, filedialog
from tkinter import messagebox, ttk

import pymupdf
from PIL import Image, ImageTk

import ui_theme as T
from version import VERSION
from label_print import (
    DEFAULT_PRINTER,
    DEFAULT_SIZE,
    build_label_pdf,
    convert_to_pdf,
    crop_geometry,
    list_printers,
    parse_pages,
    print_pdf,
    run_one,
)

CONFIG = Path(os.environ.get("APPDATA", Path.home())) / "label_print" / "config.json"
DEFAULT_SIZES = [(105.0, 87.0), (210.0, 106.0)]
# GUI 启动默认（全新机器无 config 时用它）；CLI 仍用 label_print.DEFAULT_SIZE。
DEFAULT_GUI_SIZE = (105.0, 87.0)

# 旧默认规格 108×87 已改为 105×87。存量机器的 config 里还存着旧尺寸库，
# 只改 DEFAULT_SIZES 对它们无效，必须在读配置时迁移。
_SIZE_RENAMES = {(108.0, 87.0): (105.0, 87.0)}


def migrate_sizes(sizes) -> list[tuple[float, float]]:
    """把存量配置里的旧默认尺寸换成新值；用户自建的其它尺寸原样保留。"""
    out: list[tuple[float, float]] = []
    for w, h in sizes:
        pair = _SIZE_RENAMES.get((float(w), float(h)), (float(w), float(h)))
        if pair not in out:
            out.append(pair)
    return out


def load_config() -> dict:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(data: dict) -> None:
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# PICO-8 街机配色（模板 12 :root 原值；HEAD = 卡片标题带 = PANEL2）
FONT = "Consolas"          # 等宽；中文由 tk 自动回退到系统字体
F_BRAND = (FONT, 13, "bold")
F_TITLE = (FONT, 10, "bold")
F_BODY = (FONT, 10)
F_SMALL = (FONT, 9)
F_LOG = (FONT, 9)

BLACK, DEEP = "#000000", "#0d0b1f"
PANEL, PANEL2 = "#1d2b53", "#233b6b"
WHITE, DIM = "#fff1e8", "#5a6a94"
BLUE, YELLOW, GREEN = "#29adff", "#ffec27", "#00e436"
RED, INDIGO = "#ff004d", "#83769c"
FIELD, FIELD_HI, LINE = "#000000", "#0d0b1f", "#233b6b"
ACCENT, ACCENT_DEEP = "#29adff", "#0d0b1f"
DANGER, OK = "#ff004d", "#00e436"
HEAD, SCAN = "#233b6b", 36
BTN_FG2 = "#fff1e8"

PAD = 14
GAP = 10
HEAD_H, FOOT_H, MARGIN = 52, 58, 16
LEFT_W = 348


def _res(name: str) -> Path:
    """定位随包资源：源码运行取脚本目录，PyInstaller 打包后取 _MEIPASS。"""
    base = getattr(sys, "_MEIPASS", None) or Path(__file__).parent
    return Path(base) / name


class PixelButton:
    """像素按钮：一张 Label + 三态底图。宽度按文字实测宽度算，不留空白。"""

    _alive: "list[PixelButton]" = []   # 强引用所有实例：否则 GC 回收掉
    # PhotoImage 后，按钮就变成一条黑色横线（诡异但真实发生过）

    def __init__(self, parent, text, command, color=T.BLUE, size=10,
                 fg=T.BG, pad_x=14, pad_y=6, h=None):
        self.command = command
        self.enabled = True
        self.color = color
        self.text = text
        self.size, self.fg = size, fg
        px = max(11, int(size * 1.35))      # tk 是 pt，PIL 是 px，换算一下才一样大
        self.font = T.load_font(text, px)
        w = int(self.font.getlength(text)) + pad_x
        h = h or (px + 10 + pad_y * 2)
        self.w, self.h = w, h
        self.imgs = {
            st: ImageTk.PhotoImage(T.button(w, h, color, st,
                                            text=text, fg=fg, font=self.font))
            for st in ("normal", "hover", "pressed")
        }
        try:
            pbg = parent.cget("bg")   # 位图阴影四周透明，透出父容器底色
        except Exception:
            pbg = PANEL
        self.label = tk.Label(parent, bd=0, highlightthickness=0,
                              bg=pbg, cursor="hand2",
                              image=self.imgs["normal"])
        self.label.configure(width=w + T.SHADOW, height=h + T.SHADOW)
        self.label._no_drag = True   # 按钮不参与窗口拖动
        PixelButton._alive.append(self)
        self.label.bind("<Enter>", lambda _e: self._state("hover"))
        self.label.bind("<Leave>", lambda _e: self._state("normal"))
        self.label.bind("<ButtonPress-1>", lambda _e: self._state("pressed"))
        self.label.bind("<ButtonRelease-1>", self._release)

    def _state(self, st: str) -> None:
        if self.enabled:
            self.label.configure(image=self.imgs[st])

    def _release(self, _event) -> None:
        if not self.enabled:
            return
        self._state("hover")
        self.command()

    def place(self, **kw):
        self.label.place(**kw)
        return self

    def pack(self, **kw):
        self.label.pack(**kw)
        return self

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        self.label.configure(cursor="hand2" if on else "arrow",
                             image=self.imgs["normal" if on else "pressed"])

    def set_style(self, color, fg) -> None:
        """换底色/字色（数量快捷块选中态用）；无变化不重建位图。"""
        if tuple(color) == tuple(self.color) and tuple(fg) == tuple(self.fg):
            return
        self.color, self.fg = color, fg
        self.imgs = {
            st: ImageTk.PhotoImage(T.button(self.w, self.h, color, st,
                                            text=self.text, fg=fg, font=self.font))
            for st in ("normal", "hover", "pressed")
        }
        self.label.configure(image=self.imgs["normal"])


class App:
    def __init__(self, root: Tk, files: list[Path], size, printer: str) -> None:
        self.root = root
        cfg = load_config()
        cli_files = [Path(f) for f in files]
        self.files: list[Path] = cli_files or [
            Path(p) for p in cfg.get("last_files", []) if Path(p).exists()]
        self.log_queue: queue.Queue[str] = queue.Queue()
        self.busy = False
        self.crop_img = None
        self.print_img = None
        self._tk_img = None
        self.cards: dict[str, dict] = {}
        self._bg_src = None
        self._bg_tk = None
        self._resize_job = None
        self._last_size = (0, 0)
        self.crop_box = None
        self.preview_index = 0
        self.qty_chips: dict[int, PixelButton] = {}

        self.sizes = migrate_sizes(
            [tuple(s) for s in cfg.get("sizes", DEFAULT_SIZES)] or list(DEFAULT_SIZES))
        cur = (cfg.get("w", size[0]), cfg.get("h", size[1]))
        cur = _SIZE_RENAMES.get((float(cur[0]), float(cur[1])), cur)

        root.title("自动裁剪标签打印工具  ▸  PIXEL ARCADE")
        # 无边框：标题栏由顶栏自绘（拖动 / 最小化 / 关闭都在那里）
        root.overrideredirect(True)
        root.resizable(False, False)
        root.configure(bg=BLACK)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        win_w, win_h = min(1080, sw - 80), min(730, sh - 140)
        root.geometry(f"{win_w}x{win_h}+{max(0, (sw - win_w) // 2)}"
                      f"+{max(0, (sh - win_h) // 3)}")
        self._drag_off = (0, 0)
        ico = _res("app.ico")
        if ico.exists():
            try:
                root.iconbitmap(str(ico))   # 任务栏 / Alt+Tab 的窗口图标
            except Exception:
                pass

        self.var_w = DoubleVar(value=cur[0])
        self.var_h = DoubleVar(value=cur[1])
        self.var_copies = StringVar(value=str(cfg.get("copies", 1)))
        self.var_margin = DoubleVar(value=cfg.get("margin", 3.0))
        self.var_pad = DoubleVar(value=cfg.get("pad", 3.0))
        # fit 固定 contain（等比缩放）：「原尺寸」模式几乎用不上，UI 已移除
        # 页范围不持久化：页号是针对具体文档的，跨文件粘住会打出「没有有效页」
        self.var_pages = StringVar(value="")
        self.var_printer = StringVar(value=cfg.get("printer", printer or DEFAULT_PRINTER))
        self.var_size = StringVar(value=self._size_label(cur[0], cur[1]))

        self._setup_styles()
        self._build_layers()
        self._dark_titlebar()
        self.root.after(150, self._taskbar_icon)
        self.root.after(260, self._win_icon)   # 任务栏 HACK 之后再挂真图标
        self.lst_files.bind("<<ListboxSelect>>", self._on_file_select)
        self._refresh_files()
        self._load_printers()
        self.root.after(120, self._drain_log)
        self.root.bind("<Configure>", self._on_configure)
        # 最小化时临时还了系统边框；从任务栏还原（<Map>）后重新无边框
        self.root.bind("<Map>", lambda _e: self.root.after(
            60, lambda: self.root.overrideredirect(True)))
        self.var_copies.trace_add("write", lambda *_: self._update_qty_hint())
        self.var_w.trace_add("write", lambda *_: self._sync_size_label())
        self.var_h.trace_add("write", lambda *_: self._sync_size_label())
        self.var_printer.trace_add("write", lambda *_: self._update_status())
        self._update_qty_hint()
        self._sync_size_label()
        self.root.after(50, self._layout)
        if self.files:
            self.root.after(1800, self.preview)

    # ---------------- ttk 像素化 ----------------
    def _setup_styles(self) -> None:
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", font=F_BODY, background=PANEL, foreground=WHITE)

        for name in ("TCombobox", "TSpinbox", "TEntry"):
            s.configure(name, fieldbackground=BLACK, background=PANEL2,
                        bordercolor=PANEL, borderwidth=3, arrowcolor=YELLOW,
                        foreground=GREEN, insertcolor=GREEN, padding=(6, 5),
                        font=F_BODY, relief="flat")
            s.map(name, fieldbackground=[("readonly", BLACK), ("disabled", PANEL)],
                  bordercolor=[("focus", GREEN), ("disabled", PANEL)],
                  foreground=[("readonly", GREEN), ("disabled", DIM)],
                  arrowcolor=[("active", WHITE)])
        for opt, val in (("background", BLACK), ("foreground", WHITE),
                         ("selectBackground", GREEN), ("selectForeground", BLACK),
                         ("borderWidth", 0)):
            self.root.option_add(f"*TCombobox*Listbox.{opt}", val)

        s.configure("Arc.Vertical.TScrollbar", background=PANEL2, troughcolor=BLACK,
                    bordercolor=BLACK, arrowcolor=YELLOW, darkcolor=PANEL2,
                    lightcolor=PANEL2, width=12, arrowsize=12, relief="flat")
        s.map("Arc.Vertical.TScrollbar", background=[("active", BLUE)])

    # ---------------- 分层 ----------------
    def _build_layers(self) -> None:
        self.bg_canvas = tk.Canvas(self.root, bg=BLACK, highlightthickness=0, bd=0)
        self.bg_canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self._bg_item = self.bg_canvas.create_image(0, 0, anchor="nw")

        for key, title in (("files", "① 文件"), ("size", "② 打印尺寸"),
                           ("print", "③ 打印"), ("preview", "④ 预览"),
                           ("log", "⑤ 日志")):
            self._make_card(key, title)

        self._build_files(self.cards["files"]["body"])
        self._build_size(self.cards["size"]["body"])
        self._build_print(self.cards["print"]["body"])
        self._build_preview(self.cards["preview"]["body"])
        self._build_log(self.cards["log"]["body"])
        self._build_header()
        self._build_footer()

    def _head_color(self) -> str:
        return HEAD

    def _taskbar_icon(self) -> None:
        """overrideredirect 窗口默认不在任务栏、也不出现在 Alt+Tab，
        给顶层 HWND 挂上 WS_EX_APPWINDOW 并重闪一次即可。"""
        try:
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.root.winfo_id())
            GWL_EXSTYLE, WS_EX_APPWINDOW = -20, 0x00040000
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_APPWINDOW)
            user32.ShowWindow(hwnd, 0)   # SW_HIDE
            user32.ShowWindow(hwnd, 5)   # SW_SHOW
        except Exception:
            pass

    def _win_icon(self) -> None:
        """源码运行时任务栏显示 Python 图标：SW_HIDE/SW_SHOW 会让 Windows
        回退到窗口类图标（Tk 默认），必须用 WM_SETICON 把 .ico 的 HICON
        直接打到顶层 HWND（大图标 = 任务栏，小图标 = Alt+Tab）。"""
        try:
            import ctypes

            ico = _res("app.ico")
            if not ico.exists():
                return
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.root.winfo_id())
            IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
            WM_SETICON, ICON_BIG, ICON_SMALL = 0x80, 1, 0
            big = user32.LoadImageW(None, str(ico), IMAGE_ICON, 32, 32,
                                    LR_LOADFROMFILE)
            small = user32.LoadImageW(None, str(ico), IMAGE_ICON, 16, 16,
                                      LR_LOADFROMFILE)
            if big:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big)
            if small:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small)
        except Exception:
            pass

    def _dark_titlebar(self) -> None:
        """Windows 标题栏改深色，否则浅色标题栏跟街机界面撕裂。"""
        try:
            import ctypes

            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            on = ctypes.c_int(1)
            for attr in (20, 19):     # DWMWA_USE_IMMERSIVE_DARK_MODE 新旧编号
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(on), ctypes.sizeof(on)
                ) == 0:
                    break
        except Exception:
            pass

    def _make_card(self, key: str, title: str) -> None:
        label = tk.Label(self.bg_canvas, bd=0, highlightthickness=0, bg=BLACK)
        inner = tk.Frame(label, bg=PANEL)
        # 从缺口角内侧铺起，面板位图的 6px 阶梯缺口才露得出来
        inner.place(x=4, y=4, relwidth=1, relheight=1, width=-8, height=-8)

        head = tk.Frame(inner, bg=self._head_color())
        head.place(x=0, y=0, relwidth=1, height=26)
        tk.Label(head, text=title, font=F_TITLE, bg=self._head_color(),
                 fg=YELLOW).pack(side="left", padx=(PAD, 0))

        body = tk.Frame(inner, bg=PANEL)
        body.pack(fill="both", expand=True, padx=PAD, pady=(34, PAD))
        self.cards[key] = {"label": label, "inner": inner, "head": head, "body": body,
                           "img": None, "rect": (0, 0, 10, 10)}

    # ---------------- 左栏 ----------------
    def _build_files(self, body) -> None:
        box = tk.Frame(body, bg=PANEL)
        box.pack(fill="both", expand=True)
        self.lst_files = tk.Listbox(
            box, height=1, font=F_SMALL, activestyle="none", selectmode="extended",
            relief="flat", bg=BLACK, fg=WHITE, highlightthickness=0, borderwidth=0,
            selectbackground=GREEN, selectforeground=BLACK)
        self.lst_files.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(box, orient="vertical", command=self.lst_files.yview,
                           style="Arc.Vertical.TScrollbar")
        sb.pack(side="right", fill="y")
        self.lst_files.configure(yscrollcommand=sb.set)

        row = tk.Frame(body, bg=PANEL)
        row.pack(fill="x", pady=(10, 0))
        for text, cmd, col, fg in (("添加", self.add_files, T.GREEN, BLACK),
                                   ("移除", self.remove_selected, T.ORANGE, BLACK),
                                   ("清空", self.clear_files, T.RED, WHITE)):
            PixelButton(row, text, cmd, color=col, size=9, fg=fg,
                        pad_x=12).pack(side="left", padx=(0, 8))

    def _build_size(self, body) -> None:
        row = tk.Frame(body, bg=PANEL)
        row.pack(fill="x")
        tk.Label(row, text="尺寸", font=F_SMALL, bg=PANEL, fg=BLUE).pack(side="left")
        self.cmb_size = ttk.Combobox(row, textvariable=self.var_size,
                                     state="readonly", width=13)
        self.cmb_size.pack(side="left", padx=(8, 6))
        self.cmb_size.bind("<<ComboboxSelected>>", self._on_size_pick)
        PixelButton(row, "自定义", self._open_size_editor, color=T.INDIGO,
                    size=9, fg=T.BG, pad_x=12).pack(side="left")

    def _build_print(self, body) -> None:
        self.lbl_qty = tk.Label(self.cards["print"]["head"], text="", font=F_SMALL,
                                bg=self._head_color(), fg=GREEN)
        self.lbl_qty.pack(side="right", padx=(0, PAD))

        row = tk.Frame(body, bg=PANEL)
        row.pack(fill="x")
        tk.Label(row, text="数量", font=F_SMALL, bg=PANEL, fg=BLUE).pack(side="left")
        self.ent_copies = ttk.Entry(row, textvariable=self.var_copies, width=6,
                                    justify="center")
        self.ent_copies.pack(side="left", padx=(8, 0))
        # 上下调节放在输入框右侧，竖排两个小方块（Spinbox 内置箭头太小看不清）
        arrows = tk.Frame(row, bg=PANEL)
        arrows.pack(side="left", padx=(3, 0))
        PixelButton(arrows, "▲", lambda: self._bump_copies(1), color=T.PANEL2,
                    size=7, fg=BTN_FG2, pad_x=4, pad_y=0, h=10).pack()
        PixelButton(arrows, "▼", lambda: self._bump_copies(-1), color=T.PANEL2,
                    size=7, fg=BTN_FG2, pad_x=4, pad_y=0, h=10).pack()
        self.spn_copies = self.ent_copies   # 兼容旧引用

        tk.Frame(row, bg=PANEL2, width=3).pack(side="left", fill="y", padx=(10, 4))
        for n in (1, 2, 5, 10):
            btn = PixelButton(row, str(n), lambda n=n: self.var_copies.set(str(n)),
                              color=T.PANEL2, size=9, fg=BTN_FG2, pad_x=12)
            btn.pack(side="left", padx=(4, 0))
            self.qty_chips[n] = btn
        self._refresh_qty_chips()

        row2 = tk.Frame(body, bg=PANEL)
        row2.pack(fill="x", pady=(10, 0))
        tk.Label(row2, text="页范围", font=F_SMALL, bg=PANEL, fg=BLUE).pack(side="left")
        self.ent_pages = ttk.Entry(row2, textvariable=self.var_pages, width=8)
        self.ent_pages.pack(side="left", padx=(8, 8))
        tk.Label(row2, text="留空=全部 1,3,5 2-4", font=F_SMALL, bg=PANEL,
                 fg=DIM).pack(side="left")

        row3 = tk.Frame(body, bg=PANEL)
        row3.pack(fill="x", pady=(10, 0))
        tk.Label(row3, text="打印机", font=F_SMALL, bg=PANEL, fg=BLUE).pack(side="left")
        self.cmb_printer = ttk.Combobox(row3, textvariable=self.var_printer,
                                        width=16)
        self.cmb_printer.pack(side="left", fill="x", expand=True, padx=(8, 6))
        PixelButton(row3, "刷新", self._load_printers, color=T.BLUE,
                    size=9, fg=T.BG, pad_x=12).pack(side="left")

    # ---------------- 右栏 ----------------
    def _build_preview(self, body) -> None:
        """双栏：左边裁剪预览（原页+裁切框），右边打印预览（成品）。"""
        panes = tk.Frame(body, bg=PANEL)
        panes.pack(fill="both", expand=True)
        panes.columnconfigure(0, weight=1, uniform="pv")
        panes.columnconfigure(1, weight=1, uniform="pv")
        panes.rowconfigure(0, weight=1)

        self.canvas_crop, self.lbl_crop = self._pane(panes, 0, "裁剪预览",
                                                     "原页 · 黄框内保留")
        self.canvas_print, self.lbl_print = self._pane(panes, 1, "打印预览",
                                                       "成品 · 实际打出去的样子")
        self.canvas = self.canvas_print      # 兼容既有引用

        bar = tk.Frame(body, bg=PANEL)
        bar.pack(fill="x", pady=(10, 0))
        PixelButton(bar, "刷新预览", self.preview, color=T.YELLOW,
                    size=9, fg=T.BG, pad_x=14).pack(side="right")

    def _pane(self, parent, col: int, title: str, hint: str):
        pane = tk.Frame(parent, bg=PANEL)
        pane.grid(row=0, column=col, sticky="nsew",
                  padx=(0, 6) if col == 0 else (6, 0))
        head = tk.Frame(pane, bg=PANEL)
        head.pack(fill="x", pady=(0, 6))
        tk.Label(head, text=title, font=F_TITLE, bg=PANEL, fg=BLUE).pack(side="left")
        lbl = tk.Label(head, text=hint, font=F_SMALL, bg=PANEL, fg=DIM)
        lbl.pack(side="right")
        canvas = tk.Canvas(pane, bg=BLACK, highlightthickness=1,
                           highlightbackground=T.hx(T.PANEL2), bd=0)
        canvas.pack(fill="both", expand=True)
        canvas.bind("<Configure>", lambda _e: self._redraw_preview())
        return canvas, lbl

    def _build_log(self, body) -> None:
        self.txt_log = tk.Text(body, height=7, font=F_LOG, wrap="word", bg=BLACK,
                               fg=WHITE, relief="flat", bd=0, highlightthickness=0,
                               padx=10, pady=6, insertbackground=GREEN,
                               spacing1=1, spacing3=1)
        self.txt_log.pack(fill="both", expand=True)
        self.txt_log.tag_configure("ok", foreground=GREEN)
        self.txt_log.tag_configure("bad", foreground=RED)
        self.txt_log.tag_configure("dim", foreground=DIM)
        self.txt_log.configure(state="disabled")

    # ---------------- 顶栏 / 底栏 ----------------
    def _build_header(self) -> None:
        """无边框窗口的标题栏：品牌 + 窗口控制 + 使用说明/关于，整条可拖动。"""
        head_bg = DEEP
        self.header = tk.Label(self.bg_canvas, bd=0, highlightthickness=0, bg=BLACK)
        inner = tk.Frame(self.header, bg=head_bg)
        inner.place(x=0, y=0, relwidth=1, relheight=1, height=-4)

        left = tk.Frame(inner, bg=head_bg)
        left.pack(side="left", padx=(14, 0))
        logo = _res("app_icon.png")
        if logo.exists():
            im = Image.open(logo).resize((30, 30), Image.NEAREST)
            self._logo_tk = ImageTk.PhotoImage(im)
            tk.Label(left, image=self._logo_tk, bg=head_bg).pack(side="left")
        else:  # 图标缺失时退回字符 logo
            tk.Label(left, text="▚", font=(FONT, 16, "bold"), bg=head_bg,
                     fg=GREEN).pack(side="left")
        tk.Label(left, text="自动裁剪标签打印工具", font=F_BRAND, bg=head_bg,
                 fg=YELLOW).pack(side="left", padx=(8, 0))
        tk.Label(left, text="PIXEL ARCADE", font=(FONT, 9), bg=head_bg,
                 fg=BLUE).pack(side="left", padx=(10, 0), pady=(4, 0))

        right = tk.Frame(inner, bg=head_bg)
        right.pack(side="right", padx=(0, 14))

        def ctl(text, cmd, hover):
            lb = tk.Label(right, text=text, font=(FONT, 11, "bold"), bg=head_bg,
                          fg=WHITE, cursor="hand2", width=3, pady=2)
            lb.pack(side="left", padx=(2, 0))
            lb.bind("<Button-1>", lambda _e: cmd())
            lb.bind("<Enter>", lambda _e: lb.configure(fg=hover))
            lb.bind("<Leave>", lambda _e: lb.configure(fg=WHITE))
            lb._no_drag = True
            return lb

        self.btn_help = PixelButton(right, "使用说明", self.show_help,
                                    color=T.BLUE, size=9, fg=T.BG, pad_x=12)
        self.btn_help.pack(side="left", padx=(10, 0))
        self.btn_about = PixelButton(right, "关于", self.show_about,
                                     color=T.INDIGO, size=9, fg=T.BG, pad_x=12)
        self.btn_about.pack(side="left", padx=(6, 0))
        ctl("─", self._minimize, YELLOW)
        ctl("✕", self.root.destroy, RED)

        # 打印机状态放正中：pack(side=right) 的按钮组之外，用 place 居中
        stat = tk.Frame(inner, bg=head_bg)
        stat.place(relx=0.5, rely=0.5, anchor="center")
        self.dot = tk.Canvas(stat, width=10, height=10, bg=head_bg,
                             highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 8))
        self.dot.create_rectangle(1, 1, 9, 9, fill=GREEN, outline="")
        self.lbl_printer = tk.Label(stat, text=self.var_printer.get(), font=F_SMALL,
                                    bg=head_bg, fg=WHITE)
        self.lbl_printer.pack(side="left")

        self._drag_bind_tree(self.header)

    def _drag_bind_tree(self, widget) -> None:
        """整条标题栏都能拖窗口；按钮标了 _no_drag 不参与。"""
        if getattr(widget, "_no_drag", False):
            return
        widget.bind("<Button-1>", self._drag_start)
        widget.bind("<B1-Motion>", self._drag_move)
        for child in widget.winfo_children():
            self._drag_bind_tree(child)

    def _minimize(self) -> None:
        """overrideredirect 窗口不能直接 iconify：先还系统边框，最小化后
        从任务栏还原时（<Map>）再摘掉边框。"""
        self.root.overrideredirect(False)
        self.root.iconify()

    def _drag_start(self, event) -> None:
        self._drag_off = (event.x_root - self.root.winfo_x(),
                          event.y_root - self.root.winfo_y())

    def _drag_move(self, event) -> None:
        self.root.geometry(f"+{event.x_root - self._drag_off[0]}"
                           f"+{event.y_root - self._drag_off[1]}")

    # ---------------- 使用说明 / 关于 ----------------
    def show_help(self) -> None:
        self._dialog("使用说明", 520, 540, self._help_body)

    def show_about(self) -> None:
        self._dialog("关于", 400, 330, self._about_body)

    def _dialog(self, title: str, w: int, h: int, builder) -> tk.Toplevel:
        """像素风模态弹窗：自绘标题条（可拖动）+ 右上角关闭。"""
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.configure(bg=BLACK)
        head_bg = self._head_color()

        bar = tk.Frame(win, bg=head_bg, height=36)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        tk.Label(bar, text=f"◈ {title}", font=F_TITLE, bg=head_bg,
                 fg=YELLOW).pack(side="left", padx=(14, 0))
        xbtn = tk.Label(bar, text="✕", font=(FONT, 11, "bold"), bg=head_bg,
                        fg=WHITE, cursor="hand2", width=3)
        xbtn.pack(side="right")
        xbtn.bind("<Button-1>", lambda _e: win.destroy())
        xbtn._no_drag = True
        win.bind("<Escape>", lambda _e: win.destroy())

        body = tk.Frame(win, bg=PANEL)
        body.pack(fill="both", expand=True, padx=2, pady=(0, 2))
        builder(body)

        win.update_idletasks()
        mx, my = self.root.winfo_rootx(), self.root.winfo_rooty()
        mw = self.root.winfo_width()
        win.geometry(f"{w}x{h}+{max(0, mx + (mw - w) // 2)}+{max(0, my + 66)}")
        win.grab_set()
        win.focus_set()
        return win

    def _help_body(self, body) -> None:
        rows = (
            ("◈ 快速上手", YELLOW),
            ("1. 「添加」选 docx / xlsx / pdf，可一次多选", WHITE),
            ("2. 尺寸下拉选标签纸（105×87 / 210×106 / 自定义）", WHITE),
            ("3. 双栏预览：左=黄框内保留，右=实际打出去的样子", WHITE),
            ("4. 先点「生成 PDF」，检查后点「打印」", WHITE),
            ("", WHITE),
            ("◈ 页范围", YELLOW),
            ("留空 = 全部页；1,3,5 = 挑页；2-4 = 连续段；3- 到末页", WHITE),
            ("", WHITE),
            ("◈ 小技巧", YELLOW),
            ("· 日志里的「缩放」接近 1 = 尺寸选对了", WHITE),
            ("· 字太小就点「自定义」，把安全边 / 裁切余调到 1", WHITE),
            ("· 多页 PDF 每页各出一张标签；字太小就分两次打", WHITE),
        )
        for text, col in rows:
            tk.Label(body, text=text, font=F_BODY, bg=PANEL, fg=col,
                     anchor="w").pack(fill="x", pady=1)

    def _about_body(self, body) -> None:
        tk.Label(body, text="自动裁剪标签打印工具", font=(FONT, 17, "bold"), bg=PANEL,
                 fg=YELLOW).pack(pady=(34, 2))
        tk.Label(body, text="Word / Excel / PDF → 智能裁切 → 标签打印",
                 font=F_BODY, bg=PANEL, fg=DIM).pack()
        tk.Label(body, text=f"版本 v{VERSION}", font=F_SMALL,
                 bg=PANEL, fg=BLUE).pack(pady=(4, 0))
        tk.Frame(body, bg=PANEL2, height=2).pack(fill="x", padx=60, pady=(16, 12))
        tk.Label(body, text="开发者", font=F_SMALL, bg=PANEL, fg=BLUE).pack()
        tk.Label(body, text="Will Joel / Zhuowei Lu", font=(FONT, 13, "bold"),
                 bg=PANEL, fg=WHITE).pack(pady=(4, 2))
        tk.Label(body, text="luzhuowei@foxmail.com", font=F_SMALL,
                 bg=PANEL, fg=BLUE).pack()
        tk.Label(body, text="Python · PyMuPDF · PIL · Win32 GDI", font=(FONT, 8),
                 bg=PANEL, fg=DIM).pack(pady=(10, 0))

    def _build_footer(self) -> None:
        self.footer = tk.Label(self.bg_canvas, bd=0, highlightthickness=0, bg=BLACK)
        inner = tk.Frame(self.footer, bg=DEEP)
        inner.place(x=0, y=4, relwidth=1, relheight=1, height=-4)

        self.lbl_status = tk.Label(inner, text="", font=F_SMALL,
                                   bg=DEEP, fg=WHITE, anchor="w")
        self.lbl_status.place(x=18, rely=0.5, anchor="w")

        self.btn_go = PixelButton(inner, "打印", self.print_only,
                                  color=T.GREEN, size=10, fg=T.BG, pad_x=18)
        self.btn_go.place(relx=1.0, rely=0.5, x=-18, anchor="e")
        self.btn_pdf = PixelButton(inner, "生成 PDF", lambda: self.start(False),
                                   color=T.PANEL2, size=9, fg=BTN_FG2, pad_x=14)
        self.btn_pdf.place(relx=1.0, rely=0.5,
                           x=-(18 + self.btn_go.w + 10), anchor="e")

    # ---------------- 尺寸管理 ----------------
    def _size_label(self, w: float, h: float) -> str:
        return f"{w:g} × {h:g}"

    def _sync_size_label(self) -> None:
        try:
            cur = self._size_label(self.var_w.get(), self.var_h.get())
        except Exception:
            return
        labels = [self._size_label(*s) for s in self.sizes]
        if getattr(self, "cmb_size", None) is not None:
            self.cmb_size.configure(values=labels)
        self.var_size.set(cur if cur in labels else f"{cur}（自定义）")
        self._update_status()

    def _on_size_pick(self, _event=None) -> None:
        text = self.var_size.get().replace("（自定义）", "").strip()
        for w, h in self.sizes:
            if self._size_label(w, h) == text:
                self.var_w.set(w)
                self.var_h.set(h)
                self._update_status()
                return

    def _open_size_editor(self) -> None:
        # 复用已打开的弹窗（连点/双击不会叠出多个模态层）
        cur = getattr(self, "_size_editor", None)
        if cur is not None and cur.winfo_exists():
            cur.lift()
            return
        try:
            self._size_editor = SizeEditor(self.root, self)
        except Exception:
            # 构建失败必须销毁半成品，否则残留 grab 会锁死主窗口
            win = getattr(self, "_size_editor", None)
            if win is not None and win.winfo_exists():
                win.destroy()
            self._size_editor = None
            raise

    # ---------------- 布局与主题渲染 ----------------
    def _on_configure(self, event) -> None:
        if event.widget is not self.root:
            return
        if (event.width, event.height) == self._last_size:
            return
        self._last_size = (event.width, event.height)
        if self._resize_job is not None:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(160, self._layout)

    def _layout(self) -> None:
        self._resize_job = None
        w, h = self.root.winfo_width(), self.root.winfo_height()
        if w < 300 or h < 240:
            return
        top = HEAD_H + 10
        bottom = h - FOOT_H - MARGIN
        size_h, print_h = 88, 178
        rx = MARGIN + LEFT_W + GAP
        rw = w - rx - MARGIN
        files_h = max(104, bottom - top - GAP * 2 - size_h - print_h)
        preview_h = max(150, bottom - top - GAP - 160)

        self.header.place(x=0, y=0, width=w, height=HEAD_H)
        self.footer.place(x=0, y=h - FOOT_H, width=w, height=FOOT_H)
        self._put("files", MARGIN, top, LEFT_W, files_h)
        self._put("size", MARGIN, top + files_h + GAP, LEFT_W, size_h)
        self._put("print", MARGIN, top + files_h + GAP + size_h + GAP, LEFT_W, print_h)
        self._put("preview", rx, top, rw, preview_h)
        self._put("log", rx, top + preview_h + GAP, rw,
                  max(110, bottom - top - preview_h - GAP))
        self._render_theme(w, h)

    def _put(self, key: str, x: int, y: int, w: int, h: int) -> None:
        w, h = max(w, 40), max(h, 40)
        self.cards[key]["rect"] = (x, y, w, h)
        self.cards[key]["label"].place(x=x, y=y, width=w, height=h)

    def _render_theme(self, w: int, h: int) -> None:
        """按当前几何重新生成星空背景与所有像素面板。"""
        self._bg_src = T.starfield(w, h)
        self._bg_tk = ImageTk.PhotoImage(self._bg_src)
        self.bg_canvas.itemconfigure(self._bg_item, image=self._bg_tk)

        for card in self.cards.values():
            x, y, cw, ch = card["rect"]
            img = T.panel_with_head(cw, ch, T.rgb(PANEL), head=26,
                                    head_color=T.rgb(PANEL2), scan_alpha=SCAN)
            card["img"] = ImageTk.PhotoImage(img)
            card["label"].configure(image=card["img"])

        self.header._img = ImageTk.PhotoImage(T.topbar(w, HEAD_H, SCAN))
        self.header.configure(image=self.header._img)
        self.footer._img = ImageTk.PhotoImage(T.bottombar(w, FOOT_H, SCAN))
        self.footer.configure(image=self.footer._img)

    # ---------------- 打印数量 ----------------
    def _copies(self) -> int:
        try:
            n = int(str(self.var_copies.get()).strip())
        except ValueError:
            return 1
        return max(1, min(n, 9999))

    def _bump_copies(self, delta: int) -> None:
        self.var_copies.set(str(max(1, self._copies() + delta)))

    def _refresh_qty_chips(self) -> None:
        cur = self._copies()
        for n, btn in self.qty_chips.items():
            on = n == cur
            btn.set_style(T.GREEN if on else T.PANEL2, T.BG if on else T.WHITE)

    def _update_qty_hint(self) -> None:
        n, files = self._copies(), len(self.files)
        self._refresh_qty_chips()
        self._update_status()
        if getattr(self, "lbl_qty", None) is not None:
            self.lbl_qty.configure(
                text=f"合计 {n * files} 张" if files else f"每个 {n} 张")

    def _update_status(self) -> None:
        if getattr(self, "lbl_status", None) is None:
            return
        try:
            size = self.var_size.get()
        except Exception:
            size = "—"
        total = self._copies() * max(1, len(self.files))
        printer = self.var_printer.get().strip() or "未选择打印机"
        self.lbl_status.configure(text=f"◈ {size} mm   ▸   {total} 张   ▸   {printer}")
        if getattr(self, "lbl_printer", None) is not None:
            self.lbl_printer.configure(text=printer)

    # ---------------- 文件列表 ----------------
    def _on_file_select(self, _event=None) -> None:
        """点列表里的某个文件，双栏预览就切到那一个。"""
        sel = self.lst_files.curselection()
        if not sel or self.busy:
            return
        idx = sel[0]
        if idx == self.preview_index or idx >= len(self.files):
            return
        self.preview_index = idx
        self.preview()

    def _sync_preview_selection(self) -> None:
        """预览完成后让列表选中项与正在预览的文件保持一致。"""
        if 0 <= self.preview_index < self.lst_files.size():
            self.lst_files.selection_clear(0, "end")
            self.lst_files.selection_set(self.preview_index)
            self.lst_files.see(self.preview_index)

    def _refresh_files(self) -> None:
        self.lst_files.delete(0, "end")
        for f in self.files:
            self.lst_files.insert("end", f" {f.name}")
        if self.preview_index >= len(self.files):
            self.preview_index = max(0, len(self.files) - 1)
        self._update_qty_hint()

    def add_files(self) -> None:
        picked = filedialog.askopenfilenames(
            title="选择要打印的标签文件",
            filetypes=[("Word / Excel / PDF", "*.docx *.doc *.wps *.rtf *.pdf "
                                              "*.xlsx *.xls *.xlsm *.et"),
                       ("全部文件", "*.*")],
        )
        for p in picked:
            path = Path(p)
            if path not in self.files:
                self.files.append(path)
        self._refresh_files()

    def remove_selected(self) -> None:
        for i in sorted(self.lst_files.curselection(), reverse=True):
            del self.files[i]
        self._refresh_files()

    def clear_files(self) -> None:
        self.files.clear()
        self._refresh_files()

    def _load_printers(self) -> None:
        try:
            names = list_printers()
        except Exception:
            names = []
        if names:
            self.cmb_printer.configure(values=names)
            if self.var_printer.get() not in names:
                default = next((n for n in names if "TM-C3520" in n.upper()), names[-1])
                self.var_printer.set(default)

    # ---------------- 日志 ----------------
    def log(self, text: str) -> None:
        self.log_queue.put(text)

    def _drain_log(self) -> None:
        while True:
            try:
                line = self.log_queue.get_nowait()
            except queue.Empty:
                break
            tag = "bad" if line.lstrip().startswith("×") else (
                "ok" if "已送印" in line else ("dim" if line.startswith("      ") else ""))
            self.txt_log.configure(state="normal")
            self.txt_log.insert("end", line + "\n", (tag,) if tag else ())
            self.txt_log.see("end")
            self.txt_log.configure(state="disabled")
        self.root.after(120, self._drain_log)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.btn_pdf.set_enabled(not busy)
        self.btn_go.set_enabled(not busy)
        self.cmb_printer.configure(state="readonly" if not busy else "disabled")
        if busy:
            self.lbl_status.configure(text="▶ 处理中…")
        else:
            self._update_status()

    # ---------------- 预览（双栏） ----------------
    def _params(self) -> dict:
        return {
            "size": (self.var_w.get(), self.var_h.get()),
            "pad": self.var_pad.get(),
            "margin": self.var_margin.get(),
            "fit": "contain",
            "pages": self.var_pages.get().strip(),
        }

    @staticmethod
    def _page_total(pdf: Path) -> int:
        doc = pymupdf.open(str(pdf))
        total = doc.page_count
        doc.close()
        return total

    @staticmethod
    def _first_page_of(pdf: Path, text: str) -> int:
        """预览要对着「选中的第一页」，否则页范围和预览对不上。"""
        try:
            picked = parse_pages(text, App._page_total(pdf))
            return picked[0] if picked else 0
        except Exception:
            return 0

    def preview(self) -> None:
        """一次刷新两个预览：裁剪（原页 + 裁切框）与打印（成品）。"""
        if not self.files:
            messagebox.showinfo("提示", "先添加一个文件。")
            return
        if self.busy:
            return
        self._set_busy(True)
        threading.Thread(target=self._preview_worker, args=(self._params(),),
                         daemon=True).start()

    def crop_preview(self) -> None:
        """两个预览是一起刷的，留这个入口只为兼容旧调用。"""
        self.preview()

    def _preview_worker(self, params: dict) -> None:
        """一次转换同时产出两种预览，不重复走 WPS 转换。"""
        try:
            idx = min(self.preview_index, len(self.files) - 1)
            src = self.files[idx]
            self.log(f"预览（第 {idx + 1} 个文件）：{src.name}")
            note: list[str] = []
            pdf = (src if src.suffix.lower() == ".pdf"
                   else convert_to_pdf(src, note=note))
            for msg in note:
                self.log(f"  {msg}")
            total = self._page_total(pdf)
            page_no = self._first_page_of(pdf, params.get("pages", ""))

            geo = crop_geometry(pdf, params["size"], params["pad"],
                                params["margin"], params["fit"], page=page_no)
            doc = pymupdf.open(str(pdf))
            pix = doc[page_no].get_pixmap(dpi=110)
            doc.close()
            raw = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            kx = raw.width / geo["page"].width
            ky = raw.height / geo["page"].height
            box = (int(geo["clip"].x0 * kx), int(geo["clip"].y0 * ky),
                   int(geo["clip"].x1 * kx), int(geo["clip"].y1 * ky))

            out = Path(os.environ.get("TEMP", ".")) / "_label_preview.pdf"
            info = build_label_pdf(pdf, out, params["size"], pad=params["pad"],
                                   margin=params["margin"], fit=params["fit"],
                                   pages=parse_pages(params.get("pages"), total))
            doc = pymupdf.open(str(info["pdf"]))
            pix2 = doc[0].get_pixmap(dpi=110)
            doc.close()
            final = Image.frombytes("RGB", (pix2.width, pix2.height), pix2.samples)

            self.crop_img, self.crop_box = raw, box
            self.print_img = final
            self.log(f"      原页 {geo['page_mm'][0]:.1f}×{geo['page_mm'][1]:.1f}mm，"
                     f"保留 {geo['keep_mm'][0]:.1f}×{geo['keep_mm'][1]:.1f}mm，"
                     f"缩放 {geo['scale']:.3f}")
            n = info.get("page_count", 1)
            cmeta = f"裁剪框 {geo['keep_mm'][0]:.1f} × {geo['keep_mm'][1]:.1f} mm"
            pmeta = (f"{info['page_mm'][0]:g} × {info['page_mm'][1]:g} mm · "
                     f"缩放 {info['scale']:.3f}" + (f" · {n} 页" if n > 1 else ""))
            self.root.after(0, lambda t=cmeta: self.lbl_crop.configure(text=t))
            self.root.after(0, lambda t=pmeta: self.lbl_print.configure(text=t))
            self.root.after(0, self._redraw_preview)
            self.root.after(0, self._sync_preview_selection)
        except Exception as exc:
            self.log(f"× 预览失败：{exc}")
        finally:
            self.root.after(0, lambda: self._set_busy(False))

    def render_final(self, pdf: Path) -> None:
        """打印完成后，用成品 PDF 刷新右侧「打印预览」。"""
        doc = pymupdf.open(str(pdf))
        pix = doc[0].get_pixmap(dpi=110)
        doc.close()
        self.print_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        self.root.after(0, self._redraw_preview)

    def _redraw_preview(self) -> None:
        self._draw_pane(self.canvas_crop, self.crop_img, self.crop_box,
                        "█ 黄框内 = 保留")
        self._draw_pane(self.canvas_print, self.print_img)

    def _draw_pane(self, canvas, src: Image.Image | None,
                   box=None, caption: str = "") -> None:
        canvas.delete("all")
        cw = max(canvas.winfo_width(), 60)
        ch = max(canvas.winfo_height(), 60)
        if src is None:
            canvas.create_text(cw // 2, ch // 2, text=">> 添加文件后自动生成 <<",
                               fill=DIM, font=F_SMALL)
            return
        img = src.copy()
        img.thumbnail((cw - 18, ch - 18), Image.LANCZOS)
        canvas._img = ImageTk.PhotoImage(img)   # 必须留引用，否则被 GC 掉
        x = (cw - img.width) // 2
        y = (ch - img.height) // 2
        canvas.create_rectangle(x - 1, y - 1, x + img.width, y + img.height,
                                outline=BLUE, width=2)
        canvas.create_image(x, y, anchor="nw", image=canvas._img)
        if box:
            sx = img.width / max(1, src.width)
            sy = img.height / max(1, src.height)
            bx0, by0, bx1, by1 = box
            canvas.create_rectangle(x + bx0 * sx, y + by0 * sy,
                                    x + bx1 * sx, y + by1 * sy,
                                    outline=YELLOW, width=2, dash=(8, 4))
            if caption:
                canvas.create_text(x + 6, y + 6, anchor="nw", text=caption,
                                   fill=YELLOW, font=F_SMALL)

    # ---------------- 执行 ----------------
    def start(self, do_print: bool) -> None:
        if self.busy:
            return
        if not self.files:
            messagebox.showinfo("提示", "先添加一个文件。")
            return
        if do_print:
            name = self.var_printer.get().strip()
            if not name:
                messagebox.showwarning("提示", "请先选择打印机。")
                return
            if not messagebox.askyesno(
                "确认打印",
                f"打印机：{name}\n"
                f"文件数：{len(self.files)} 个\n"
                f"数量：每个文件 {self._copies()} 张\n"
                f"页范围：{self.var_pages.get().strip() or '全部页'}\n"
                f"打印尺寸：{self.var_w.get():g}×{self.var_h.get():g} mm\n"
                f"（多页 PDF 每页各出一张标签）\n\n确认打印？",
            ):
                return
        # Tk 变量不是线程安全的：所有界面取值必须在主线程做完再交给工作线程
        params = self._params()
        params.update(copies=self._copies(), printer=self.var_printer.get().strip())
        self._set_busy(True)
        threading.Thread(target=self._worker, args=(do_print, params), daemon=True).start()

    def _worker(self, do_print: bool, params: dict) -> None:
        size = params["size"]
        copies, printer = params["copies"], params["printer"]
        pad, margin, fit = params["pad"], params["margin"], params["fit"]
        failed = 0
        try:
            for src in list(self.files):
                self.log("─" * 44)
                try:
                    info = run_one(src, size, printer, copies, pad, margin, fit,
                                   None, do_print, dpi=360, log=self.log,
                                   pages=params["pages"])
                    self.render_final(Path(info["pdf"]))
                except Exception as exc:
                    failed += 1
                    self.log(f"× {src.name}：{exc}")
            self.log("─" * 44)
            self.log("完成，全部成功。" if not failed else f"完成，{failed} 个失败。")
            self._save_prefs(size, copies, pad, margin, fit, printer)
        finally:
            self.root.after(0, lambda: self._set_busy(False))

    def print_only(self) -> None:
        """只打印已生成的 PDF，不重新裁切。"""
        if self.busy:
            return
        if not self.files:
            messagebox.showinfo("提示", "先添加一个文件。")
            return
        name = self.var_printer.get().strip()
        if not name:
            messagebox.showwarning("提示", "请先选择打印机。")
            return
        if not messagebox.askyesno(
            "确认打印",
            f"打印机：{name}\n"
            f"文件数：{len(self.files)} 个\n"
            f"数量：每个文件 {self._copies()} 张\n"
            f"打印尺寸：{self.var_w.get():g}×{self.var_h.get():g} mm\n"
            f"（打印已生成的 PDF；没有生成的会跳过）\n\n确认打印？",
        ):
            return
        params = self._params()
        params.update(copies=self._copies(), printer=name)
        self._set_busy(True)
        threading.Thread(target=self._print_only_worker, args=(params,),
                         daemon=True).start()

    def _print_only_worker(self, params: dict) -> None:
        size = params["size"]
        copies, printer = params["copies"], params["printer"]
        failed = 0
        try:
            for src in list(self.files):
                self.log("─" * 44)
                pdf = src.with_name(f"{src.stem}_{size[0]:g}x{size[1]:g}.pdf")
                if not pdf.exists():
                    failed += 1
                    self.log(f"× {src.name}：未找到 {pdf.name}，请先点「生成 PDF」")
                    continue
                try:
                    self.log(f"打印：{pdf.name}（{copies} 张）-> {printer}")
                    res = print_pdf(pdf, printer, size, copies, 360)
                    self.log(f"      纸张形态 {res['form_mm'][0]:g}×{res['form_mm'][1]:g}mm · "
                             f"{'横向' if res['orientation'] == 'landscape' else '纵向'} · "
                             f"可打印区 {res['printable_mm'][0]:.2f}×{res['printable_mm'][1]:.2f}mm")
                    if res["drained"]:
                        self.log(f"      已送印，{res['wait_seconds']}s 内离开打印队列")
                    else:
                        status = res["stuck"][0][2] if res["stuck"] else "未知"
                        self.log(f"      × 任务仍卡在打印队列（状态：{status}）—— 打印机没有接收")
                        if res.get("cancelled"):
                            self.log("        已取消该任务，请检查打印机是否在线、纸张是否装好")
                        else:
                            self.log("        任务删不掉（打印服务卡住），需重启 Print Spooler 服务")
                    self.render_final(pdf)
                except Exception as exc:
                    failed += 1
                    self.log(f"× {src.name}：{exc}")
            self.log("─" * 44)
            self.log("打印完成，全部成功。" if not failed else f"打印完成，{failed} 个失败。")
            self._save_prefs(size, copies, params["pad"], params["margin"],
                             params["fit"], printer)
        finally:
            self.root.after(0, lambda: self._set_busy(False))

    def _save_prefs(self, size, copies, pad, margin, fit, printer) -> None:
        save_config({"w": size[0], "h": size[1], "copies": copies, "pad": pad,
                     "margin": margin, "fit": fit, "printer": printer,
                     "last_files": [str(f) for f in self.files],
                     "sizes": [list(s) for s in self.sizes]})


class SizeEditor(tk.Toplevel):
    """自定义尺寸弹窗（无边框）：尺寸库管理 + 宽高 / 安全边 / 裁切余。"""

    def __init__(self, master, app: App) -> None:
        super().__init__(master)
        self.app = app
        self.configure(bg=BLACK)
        self.resizable(False, False)
        self.overrideredirect(True)          # 无边框，标题条自绘
        self._drag_off = (0, 0)

        bar = tk.Frame(self, bg=DEEP, height=36)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        title = tk.Label(bar, text="◈ 自定义尺寸", font=F_TITLE, bg=DEEP,
                         fg=YELLOW)
        title.pack(side="left", padx=(14, 0))
        xbtn = tk.Label(bar, text="✕", font=(FONT, 11, "bold"), bg=DEEP,
                        fg=WHITE, cursor="hand2", width=3)
        xbtn.pack(side="right")
        xbtn.bind("<Button-1>", lambda _e: self.destroy())
        self.bind("<Escape>", lambda _e: self.destroy())
        for wd in (bar, title):
            wd.bind("<Button-1>", self._drag_start)
            wd.bind("<B1-Motion>", self._drag_move)

        body = tk.Frame(self, bg=PANEL)
        body.pack(fill="both", expand=True, padx=4, pady=(0, 4))

        pad = 14
        tk.Label(body, text="尺寸库（选中填入）", font=F_SMALL, bg=PANEL,
                 fg=BLUE).pack(anchor="w", padx=pad, pady=(pad, 4))
        self.lst = tk.Listbox(body, height=5, width=24, font=F_BODY,
                              relief="flat", bg=BLACK, fg=WHITE,
                              highlightthickness=0, borderwidth=0,
                              selectbackground=GREEN, selectforeground=BLACK,
                              activestyle="none")
        self.lst.pack(fill="x", padx=pad)
        self.lst.bind("<<ListboxSelect>>", self._pick)
        self.lst.bind("<Double-Button-1>", lambda _e: self._pick(None))

        grid = tk.Frame(body, bg=PANEL)
        grid.pack(fill="x", padx=pad, pady=(12, 0))
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)
        rows = ((0, 0, "宽mm", "e_w", self.app.var_w),
                (0, 2, "高mm", "e_h", self.app.var_h),
                (1, 0, "安全边", "e_margin", self.app.var_margin),
                (1, 2, "裁切余", "e_pad", self.app.var_pad))
        for r, c, lbl, name, var in rows:
            tk.Label(grid, text=lbl, font=F_SMALL, bg=PANEL,
                     fg=BLUE).grid(row=r, column=c, sticky="w", pady=4)
            ent = ttk.Entry(grid, width=9)
            ent.grid(row=r, column=c + 1, sticky="w", padx=(6, 14), pady=4)
            ent.insert(0, f"{var.get():g}")
            setattr(self, name, ent)

        row1 = tk.Frame(body, bg=PANEL)
        row1.pack(fill="x", padx=pad, pady=(12, 0))
        for text, cmd, col, fg in (("新增", self._add, T.GREEN, T.BG),
                                   ("保存修改", self._update, T.BLUE, T.BG),
                                   ("删除", self._delete, T.RED, WHITE)):
            PixelButton(row1, text, cmd, color=col, size=9,
                        fg=fg, pad_x=12).pack(side="left", padx=(0, 8))

        row2 = tk.Frame(body, bg=PANEL)
        row2.pack(fill="x", padx=pad, pady=(10, pad))
        PixelButton(row2, "应用并关闭", self._apply, color=T.YELLOW,
                    size=9, fg=T.BG, pad_x=14).pack(side="left")
        PixelButton(row2, "取消", self.destroy, color=T.PANEL2,
                    size=9, fg=BTN_FG2, pad_x=12).pack(side="left", padx=8)

        self._reload()
        # 延迟到窗口映射完成后再定位 + 抢 grab：在尚未 viewable 的窗口上调
        # grab_set 会抛 TclError 把初始化拦腰打断，主窗口事件被残留 grab 劫持，
        # 表现就是整窗「卡死」（帮助/关于弹窗一直没这问题，因为没提前 grab）
        self.after(30, self._finalize)

    def _finalize(self, tries: int = 0) -> None:
        if not self.winfo_exists():
            return
        if not self.winfo_viewable():
            if tries < 40:                    # 最多等 2 秒，等不到就放弃 grab
                self.after(50, lambda: self._finalize(tries + 1))
            return
        self.update_idletasks()
        mx, my = self.app.root.winfo_rootx(), self.app.root.winfo_rooty()
        mw = self.app.root.winfo_width()
        self.geometry(f"+{max(0, mx + (mw - 360) // 2)}+{max(0, my + 90)}")
        self.lift()
        try:
            self.grab_set()
        except Exception:
            pass
        self.focus_set()

    def _drag_start(self, event) -> None:
        self._drag_off = (event.x_root - self.winfo_x(),
                          event.y_root - self.winfo_y())

    def _drag_move(self, event) -> None:
        self.geometry(f"+{event.x_root - self._drag_off[0]}"
                      f"+{event.y_root - self._drag_off[1]}")

    def _reload(self) -> None:
        self.lst.delete(0, "end")
        for w, h in self.app.sizes:
            self.lst.insert("end", f"  {w:g} × {h:g}")

    def _pick(self, _event) -> None:
        sel = self.lst.curselection()
        if not sel:
            return
        w, h = self.app.sizes[sel[0]]
        for ent, val in ((self.e_w, w), (self.e_h, h)):
            ent.delete(0, "end")
            ent.insert(0, f"{val:g}")

    def _read_size(self):
        try:
            w = float(self.e_w.get().strip())
            h = float(self.e_h.get().strip())
        except ValueError:
            messagebox.showwarning("提示", "宽高要填数字。", parent=self)
            return None
        if not (1 <= w <= 2000 and 1 <= h <= 2000):
            messagebox.showwarning("提示", "宽高需在 1–2000 mm 之间。", parent=self)
            return None
        return w, h

    def _read(self):
        return self._read_size()

    def _read_offsets(self):
        """读安全边 / 裁切余；不合法时返回 None。"""
        try:
            margin = float(self.e_margin.get().strip())
            pad = float(self.e_pad.get().strip())
        except ValueError:
            messagebox.showwarning("提示", "安全边 / 裁切余要填数字。", parent=self)
            return None
        if not (0 <= margin <= 100 and 0 <= pad <= 100):
            messagebox.showwarning("提示", "安全边 / 裁切余需在 0–100 mm 之间。",
                                   parent=self)
            return None
        return margin, pad

    def _add(self) -> None:
        val = self._read_size()
        if not val:
            return
        if val in self.app.sizes:
            messagebox.showinfo("提示", "这个尺寸已经在了。", parent=self)
            return
        self.app.sizes.append(val)
        self._reload()
        self.lst.selection_clear(0, "end")
        self.lst.selection_set("end")

    def _update(self) -> None:
        sel = self.lst.curselection()
        if not sel:
            messagebox.showinfo("提示", "先选中要修改的尺寸。", parent=self)
            return
        val = self._read_size()
        if not val:
            return
        self.app.sizes[sel[0]] = val
        self._reload()
        self.lst.selection_set(sel[0])

    def _delete(self) -> None:
        sel = self.lst.curselection()
        if not sel:
            messagebox.showinfo("提示", "先选中要删除的尺寸。", parent=self)
            return
        if len(self.app.sizes) <= 1:
            messagebox.showwarning("提示", "至少保留一个尺寸。", parent=self)
            return
        del self.app.sizes[sel[0]]
        self._reload()

    def _apply(self) -> None:
        val = self._read_size() or (self.app.sizes[0] if self.app.sizes else DEFAULT_SIZE)
        self.app.var_w.set(val[0])
        self.app.var_h.set(val[1])
        offs = self._read_offsets()
        if offs:
            self.app.var_margin.set(offs[0])
            self.app.var_pad.set(offs[1])
        self.app._sync_size_label()
        self.destroy()


def launch(default_files=(), size=DEFAULT_GUI_SIZE, printer: str = DEFAULT_PRINTER) -> None:
    try:  # 高 DPI 屏别糊（必须在建窗口之前）
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = Tk()
    App(root, list(default_files), size, printer)
    root.mainloop()


if __name__ == "__main__":
    launch()
