# -*- coding: utf-8 -*-
"""打包成 exe 时的入口：拖文件进来就带着文件开界面，双击则是空界面。

--selftest [文件]：无界面自检，结果写到 %TEMP%\\label_print_selftest.txt。
"""
import os
import sys

# windowed 模式下 sys.stdout/stderr 是 None，任何 print 都会炸，先兜住
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from label_print import DEFAULT_PRINTER  # noqa: E402


def _selftest(args: list[str]) -> int:
    import tempfile
    import traceback
    from pathlib import Path

    import pymupdf

    from label_print import build_label_pdf, convert_to_pdf, find_wps_cli, list_printers

    lines: list[str] = []
    code = 0
    try:
        lines.append(f"exe          = {sys.executable}")
        lines.append(f"printers     = {list_printers()}")
        lines.append(f"wps_cli      = {find_wps_cli()}")
        if args:
            src = Path(args[0])
            lines.append(f"converting   = {src}")
            pdf = convert_to_pdf(src)
        else:
            pdf = Path(tempfile.mkdtemp(prefix="selftest_")) / "a4.pdf"
            doc = pymupdf.open()
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 72), "selftest")
            doc.save(str(pdf))
            doc.close()
            lines.append("converting   = built-in blank A4")
        out = Path(tempfile.mkdtemp(prefix="selftest_")) / "out.pdf"
        info = build_label_pdf(pdf, out, (210.0, 106.0))
        lines.append(f"result_pdf   = {info['pdf']}")
        lines.append(f"page_mm      = {info['page_mm']}")
        lines.append(f"scale        = {info['scale']:.4f}")
        lines.append("status       = OK")
    except Exception:
        code = 1
        lines.append("status       = FAIL")
        lines.append(traceback.format_exc())

    report = Path(tempfile.gettempdir()) / "label_print_selftest.txt"
    report.write_text("\n".join(lines), encoding="utf-8")
    return code


def _main() -> int:
    argv = sys.argv[1:]
    if "--selftest" in argv:
        return _selftest([a for a in argv if a != "--selftest"])

    from label_print_gui import DEFAULT_GUI_SIZE, launch

    launch(default_files=[a for a in argv if not a.startswith("-")],
           size=DEFAULT_GUI_SIZE, printer=DEFAULT_PRINTER)
    return 0


if __name__ == "__main__":
    sys.exit(_main())
