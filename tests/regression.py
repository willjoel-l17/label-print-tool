# -*- coding: utf-8 -*-
"""回归冒烟：python tests/regression.py

自动生成测试样本（不依赖桌面/Temp 残留文件），跑完打印 PASS/FAIL 与截图路径。
截图落在系统临时目录 label_print_regression/ 下，供人眼复核。
"""
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pymupdf  # noqa: E402
from PIL import ImageGrab  # noqa: E402

import label_print_gui as G  # noqa: E402

WORK = Path(tempfile.gettempdir()) / "label_print_regression"
WORK.mkdir(parents=True, exist_ok=True)
SIZE = (105.0, 87.0)


def make_fixtures() -> tuple[Path, Path]:
    """两个 A5 竖版 PDF 样本，缺了才造。"""
    out = []
    for i, name in enumerate(("test_label.pdf", "test_label_2.pdf"), start=1):
        p = WORK / name
        if not p.exists():
            doc = pymupdf.open()
            page = doc.new_page(width=420, height=595)
            page.insert_text((60, 80), f"TEST LABEL {i}", fontsize=28,
                             fontname="china-s")
            page.insert_text((60, 120), f"YK-000{100 + i}", fontsize=16,
                             fontname="china-s")
            page.insert_text((60, 160), "x" * 40, fontsize=10, fontname="china-s")
            doc.save(str(p))
            doc.close()
        out.append(p)
    return out[0], out[1]


def main() -> int:
    doc1, doc2 = make_fixtures()
    root = tk.Tk()
    app = G.App(root, [str(doc1), str(doc2)], SIZE, "EPSON TM-C3520")
    res: list[bool] = []

    def check(name, ok, extra=""):
        res.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'}  {name} {extra}")

    def idle(limit=260):
        for _ in range(limit):
            root.update()
            root.update_idletasks()
            if not app.busy:
                return
            time.sleep(0.06)

    def grab(tag=""):
        root.lift()
        root.attributes("-topmost", True)
        root.update_idletasks()
        root.update()
        x, y = root.winfo_rootx(), root.winfo_rooty()
        w, h = root.winfo_width(), root.winfo_height()
        p = WORK / f"ui{('_' + tag) if tag else ''}.png"
        ImageGrab.grab(bbox=(x - 8, y - 40, x + w + 8, y + h + 8)).save(p)
        return x, y, w, h, p

    def run():
        idle()
        w, h = root.winfo_width(), root.winfo_height()
        x, y = root.winfo_rootx(), root.winfo_rooty()
        print(f"窗口 {w}x{h}")
        print("截图:", grab()[4], "\n")

        check("星空背景", app._bg_tk is not None)
        for key, card in app.cards.items():
            cx, cy, cw, ch = card["rect"]
            lb = card["label"]
            inside = (lb.winfo_rootx() >= x - 2 and lb.winfo_rooty() >= y - 2
                      and lb.winfo_rootx() + lb.winfo_width() <= x + w + 2
                      and lb.winfo_rooty() + lb.winfo_height() <= y + h + 2)
            check(f"卡片 {key:<8}({cx},{cy},{cw},{ch})", inside)
        for nm, wd in (("文件列表", app.lst_files), ("尺寸下拉", app.cmb_size),
                       ("数量框", app.ent_copies), ("打印机", app.cmb_printer),
                       ("主按钮", app.btn_go.label)):
            check(f"控件 {nm}", wd.winfo_ismapped() and wd.winfo_width() > 1,
                  f" {wd.winfo_width()}x{wd.winfo_height()}")
        check("按钮紧凑(主按钮<=100)", app.btn_go.w <= 100, f" {app.btn_go.w}")
        values = app.cmb_size.cget("values")
        check("下拉含 105x87", "105 × 87" in values, f" {values}")
        check("打印预览出图", app.print_img is not None)
        check("裁剪预览出图", app.crop_img is not None)
        check("列表有 2 个文件", app.lst_files.size(), 2)

        app.lst_files.selection_clear(0, "end")
        app.lst_files.selection_set(1)
        app._on_file_select()
        idle()
        check("点第2个文件切换预览",
              app.preview_index == 1 and app.print_img is not None,
              f" index={app.preview_index}")
        check("列表选中项同步", app.lst_files.curselection() == (1,),
              f" {app.lst_files.curselection()}")

        app.var_size.set("105 × 87")
        app._on_size_pick()
        check("选 105x87 生效", (app.var_w.get(), app.var_h.get()), (105.0, 87.0))
        app.var_w.set(120.0)
        root.update_idletasks()
        check("手改标自定义", app.var_size.get(), "120 × 87（自定义）")

        ed = G.SizeEditor(root, app)
        root.update_idletasks()
        check("管理器 2 项", ed.lst.size(), 2)
        ed.e_w.delete(0, "end")
        ed.e_w.insert(0, "100")
        ed.e_h.delete(0, "end")
        ed.e_h.insert(0, "150")
        ed._add()
        check("新增 -> 3 项", ed.lst.size(), 3)
        ed.lst.selection_clear(0, "end")
        ed.lst.selection_set(0)
        ed._pick(None)
        check("回填输入框", ed.e_w.get(), "210")
        ed.e_w.delete(0, "end")
        ed.e_w.insert(0, "200")
        ed._update()
        check("改已有尺寸", app.sizes[0], (200.0, 106.0))
        ed.lst.selection_clear(0, "end")
        ed.lst.selection_set(2)
        ed._delete()
        check("删除 -> 2 项", len(app.sizes), 2)
        ed.destroy()

        app.var_w.set(105.0)
        app.var_h.set(87.0)
        root.update_idletasks()
        app.preview()
        idle()
        check("两栏都出图", app.crop_img is not None and app.print_img is not None)
        check("裁切框算出", app.crop_box is not None, f" {app.crop_box}")
        root.update_idletasks()
        root.update()
        print("裁剪截图:", grab("crop")[4], "\n")
        print("RESULT:", "ALL PASS" if all(res) else "SOME FAILED")
        root.destroy()

    root.after(2600, run)
    root.mainloop()
    return 0 if all(res) else 1


if __name__ == "__main__":
    sys.exit(main())
