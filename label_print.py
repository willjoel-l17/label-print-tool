# -*- coding: utf-8 -*-
"""label_print —— Word/PDF 标签「转换 → 裁切 → 打印」三步流水线。

固化的本机流程：
  1. Word/WPS 文档 -> PDF          （调用 WPS 自带本地 CLI kwpsconvert.exe）
  2. PDF -> 精确毫米尺寸页面        （PyMuPDF，矢量缩放，内容按墨迹居中）
  3. PDF -> 标签机 1:1 送印         （ctypes + GDI，按驱动 DEVMODE 精确对位）

命令行：
  python label_print.py 标签.docx                      # 默认 210x106mm，打完一张
  python label_print.py 表格标签.xlsx                  # 表格做的标签同样支持
  python label_print.py 标签.docx --no-print           # 只出 PDF，不打印
  python label_print.py a.docx b.docx --copies 2       # 批量
  python label_print.py 标签.pdf --size 100x150 --printer "EPSON TM-C3520"
  python label_print.py --list-printers
"""
from __future__ import annotations

import argparse
import ctypes
import glob
import os
import re
import zipfile
import shutil
import subprocess
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path

try:  # PyMuPDF 1.24+ 用新名字，旧版仍是 fitz
    import pymupdf
except ImportError:  # pragma: no cover
    import fitz as pymupdf

from PIL import Image

MM = 72.0 / 25.4          # mm -> pt
INCH_MM = 25.4
DEFAULT_SIZE = (210.0, 106.0)   # 宽 x 高 (mm)
DEFAULT_PRINTER = "EPSON TM-C3520"
INK_DPI = 300             # 量墨迹用的渲染分辨率
INK_THRESHOLD = 245       # 灰度低于此值算「有内容」

DOC_SUFFIXES = {".doc", ".docx", ".dot", ".dotx", ".docm", ".dotm", ".rtf", ".wps", ".wpt"}
# 表格做的标签走 WPS 的 excel2pdf 通道
SHEET_SUFFIXES = {".xlsx", ".xls", ".xlsm", ".xltx", ".xltm", ".et", ".ett"}
_CONVERT_CMD = ({s: "word2pdf" for s in DOC_SUFFIXES}
                | {s: "excel2pdf" for s in SHEET_SUFFIXES})


# --------------------------------------------------------------------------- #
# 1. Word -> PDF（WPS 本地 CLI）
# --------------------------------------------------------------------------- #
def find_wps_cli() -> Path | None:
    """定位 WPS 自带的 kwpsconvert.exe（本地转换 CLI，免安装 Node / 免云端）。"""
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Kingsoft" / "WPS Office",
        Path(os.environ.get("PROGRAMFILES", "")) / "Kingsoft" / "WPS Office",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Kingsoft" / "WPS Office",
        Path(os.environ.get("APPDATA", "")) / "Kingsoft" / "WPS Office",
    ]
    hits: list[str] = []
    for root in roots:
        if root.is_dir():
            hits += glob.glob(str(root / "*" / "office6" / "kwpsconvert.exe"))
    if not hits:
        return None
    # 版本号在路径里，字典序取最大 ≈ 最新安装的那个
    return Path(sorted(hits)[-1])


def unique_path(path: Path) -> Path:
    """避开已存在文件，绝不覆盖用户的东西。"""
    if not path.exists():
        return path
    for i in range(2, 1000):
        cand = path.with_name(f"{path.stem}({i}){path.suffix}")
        if not cand.exists():
            return cand
    raise RuntimeError(f"无法为 {path.name} 找到可用文件名")


_SHEET_XML_RE = re.compile(r"xl/worksheets/sheet\d+\.xml$")
_FIT_PAGE_SETUP = '<pageSetup fitToWidth="1" fitToHeight="1"/>'


def _fit_sheet_to_page(src: Path) -> Path:
    """未配置页面布局的表格：补上「缩放到一页」，返回转换用的临时副本。

    实测：195×134mm 的标签表格若 sheetPr/pageSetup 全空，WPS 会按默认纸张
    切成十几页碎片，逐页量墨迹就只剩一条内容。只在「完全没配过」时补——
    已有 pageSetup（显式纸张/缩放）或有手动分页符的表格原样不动。
    """
    try:
        with zipfile.ZipFile(src) as zin:
            patched: dict[str, bytes] = {}
            for item in zin.infolist():
                if not _SHEET_XML_RE.match(item.filename):
                    continue
                xml = zin.read(item.filename).decode("utf-8")
                if 'fitToPage="1"' in xml or "<brk " in xml or "<pageSetup" in xml:
                    continue
                new = re.sub(r"<sheetPr\s*/>",
                             '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>',
                             xml, count=1)
                if new == xml:
                    new = re.sub(r"(<sheetPr[^>]*>)",
                                 r'\1<pageSetUpPr fitToPage="1"/>', xml, count=1)
                if new == xml:
                    new = re.sub(r"(<worksheet[^>]*>)",
                                 r'\1<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>',
                                 xml, count=1)
                if "<pageMargins" in new:
                    new = re.sub(r"(<pageMargins[^>]*/>)",
                                 r"\1" + _FIT_PAGE_SETUP, new, count=1)
                else:
                    new = new.replace("</worksheet>",
                                      _FIT_PAGE_SETUP + "</worksheet>", 1)
                patched[item.filename] = new.encode("utf-8")
        if not patched:
            return src
        out = Path(tempfile.mkdtemp(prefix="label_fit_")) / src.name
        with zipfile.ZipFile(src) as zin, \
                zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, patched.get(item.filename)
                              or zin.read(item.filename))
        return out
    except Exception:
        return src      # 加密/损坏的表格：不阻断，交给 WPS 自己报错


def _sheet_vlines(page) -> list[float]:
    """收集页面里的竖框线 x 坐标（pt）。"""
    out = []
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] == "re":
                r = item[1]
                if r.width < 1.2 * MM and r.height > 2 * MM:
                    out.append((r.x0 + r.x1) / 2)
            elif item[0] == "l":
                a, b = item[1], item[2]
                if abs(a.x - b.x) < 0.8 and abs(a.y - b.y) > 2 * MM:
                    out.append((a.x + b.x) / 2)
    return sorted({round(x, 2) for x in out})


def _text_overflows(page) -> list[dict]:
    """找出压在竖框线上的文字——说明列宽不够，文字已溢出单元格边界。

    返回 [{text, over_mm, cell_mm}]；over_mm 是越过框线的距离。
    """
    walls = _sheet_vlines(page)
    if len(walls) < 2:
        return []
    hits: list[dict] = []
    for blk in page.get_text("dict")["blocks"]:
        if blk["type"] != 0:
            continue
        for line in blk["lines"]:
            for sp in line["spans"]:
                text = sp["text"].strip()
                if not text:
                    continue
                x0, y0, x1, y1 = sp["bbox"]
                crossed = [w for w in walls if x0 + 0.2 * MM < w < x1 - 0.2 * MM]
                if not crossed:
                    continue
                left = next((w for w in walls if w >= x0 - 0.1), x0)
                right = next((w for w in walls if w >= x1 - 0.1), x1)
                if right - left <= MM:
                    continue
                over = max(min(w - x0, x1 - w) for w in crossed)
                hits.append({"text": text, "over_mm": round(over / MM, 2),
                             "cell_mm": round((right - left) / MM, 2)})
    return hits


def _split_col_tag(tag: str, col: int, new_width: float) -> str:
    """把 <col min max> 拆成只把 col 这一列改成 new_width 的若干标签。"""
    mn = int(re.search(r'min="(\d+)"', tag).group(1))
    mx = int(re.search(r'max="(\d+)"', tag).group(1))
    if mn == mx == col:
        return re.sub(r'width="[\d.]+"', f'width="{new_width}"', tag, count=1)
    rest = re.sub(r'(min|max)="\d+"', "", tag)
    rest = re.sub(r'width="[\d.]+"', f'width="{new_width}"', rest, count=1)
    rest = rest.replace("<col", "<col", 1)
    parts = []
    if mn <= col - 1:
        parts.append(tag.replace(f'min="{mn}"', f'min="{mn}"')
                     .replace(f'max="{mx}"', f'max="{col - 1}"'))
    parts.append(rest.replace("<col", f'<col min="{col}" max="{col}"', 1))
    if col + 1 <= mx:
        parts.append(tag.replace(f'min="{mn}"', f'min="{col + 1}"'))
    return "".join(parts)


def _widen_columns(src: Path, hits: list[dict], pad_mm: float = 3.0) -> tuple[Path, list[str]] | None:
    """按溢出量加宽对应列，返回 (临时副本, 改动说明)；无可改时返回 None。

    文字 -> 单元格 -> 列，全部在本地完成；合并单元格跳过（加宽单列没意义）。
    """
    try:
        with zipfile.ZipFile(src) as zin:
            raw = {n: zin.read(n) for n in zin.namelist()}
        sheets = {n: raw[n].decode("utf-8", "replace")
                  for n in raw if _SHEET_XML_RE.match(n)}
        if not sheets:
            return None
        ss = raw.get("xl/sharedStrings.xml", b"").decode("utf-8", "replace")
        strings = ["".join(re.findall(r"<t[^>]*>([^<]*)</t>", s))
                   for s in re.findall(r"<si>(.*?)</si>", ss, re.S)]

        changed: dict[str, str] = {}
        notes: list[str] = []
        for name, xml in sheets.items():
            cell_text: dict[str, str] = {}
            for row in re.findall(r"<row[^>]*>.*?</row>", xml, re.S):
                for ref, attrs, v in re.findall(
                        r'<c r="([A-Z]+\d+)"([^>]*)>(?:<v>([^<]*)</v>)?', row):
                    if 't="s"' in attrs and v is not None:
                        cell_text[ref] = strings[int(v)]
                    elif v is not None:
                        cell_text[ref] = v
            if not cell_text:
                continue
            merged_spans = [(m[0], int(m[1]), m[2], int(m[3]))
                            for m in re.findall(
                                r'<mergeCell ref="([A-Z]+)(\d+):([A-Z]+)(\d+)"', xml)]

            def in_merge(ref: str) -> bool:
                m = re.match(r"([A-Z]+)(\d+)", ref)
                if not m:
                    return False
                c = ord(m.group(1)) - 64
                r = int(m.group(2))
                for c1, r1, c2, r2 in merged_spans:
                    if ord(c1) - 64 <= c <= ord(c2) - 64 and r1 <= r <= r2:
                        return True
                return False

            need: dict[int, float] = {}
            for h in hits:
                ref = next((r for r, t in cell_text.items() if t == h["text"]), None)
                if not ref or in_merge(ref):
                    continue
                col_letters = re.match(r"[A-Z]+", ref).group(0)
                col = 0
                for ch in col_letters:
                    col = col * 26 + (ord(ch) - 64)
                add_mm = h["over_mm"] * 2 + pad_mm
                need[col] = max(need.get(col, 0.0), add_mm / max(h["cell_mm"], 1))
            if not need:
                continue

            cols_m = re.search(r"<cols>.*?</cols>", xml, re.S)
            if cols_m:
                block = cols_m.group(0)
                new_block = block
                for col, ratio in need.items():
                    for tag in re.findall(r"<col[^>]*/>", block):
                        mn = int(re.search(r'min="(\d+)"', tag).group(1))
                        mx = int(re.search(r'max="(\d+)"', tag).group(1))
                        if not (mn <= col <= mx):
                            continue
                        w = float(re.search(r'width="([\d.]+)"', tag).group(1))
                        new_w = round(w * (1 + ratio), 2)
                        new_block = new_block.replace(
                            tag, _split_col_tag(tag, col, new_w), 1)
                        notes.append(f"{chr(64 + col) if col < 27 else col} 列 "
                                     f"宽度 {w:g}→{new_w:g}")
                if new_block != block:
                    xml = xml.replace(block, new_block, 1)
            else:
                add = "".join(
                    f'<col min="{c}" max="{c}" width="{round(9 * (1 + r), 2)}" '
                    f'customWidth="1"/>' for c, r in need.items())
                xml = re.sub(r"(<sheetData)", "<cols>" + add + "</cols>\\1",
                             xml, count=1)
                notes += [f"{c} 列加宽" for c in need]
            changed[name] = xml

        if not changed:
            return None
        out = Path(tempfile.mkdtemp(prefix="label_widen_")) / src.name
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for n, data in raw.items():
                zout.writestr(n, changed.get(n, data).encode("utf-8")
                              if n in changed else data)
        return out, notes
    except Exception:
        return None


def _run_wps(cli: Path, sub: str, src: Path, dst: Path, timeout: int) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(cli), sub, str(src), "-o", str(dst), "--json"]
    proc = subprocess.run(
        cmd, cwd=str(cli.parent), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0 or not dst.exists():
        raise RuntimeError(f"WPS 转换失败（exit {proc.returncode}）：{out.strip()[:400]}")
    return dst


def convert_to_pdf(src: Path, dst: Path | None = None, timeout: int = 300,
                   note: list[str] | None = None) -> Path:
    """把 Word / Excel（表格）/ WPS 文档转成 PDF。src 已是 PDF 时原样返回。

    按扩展名选 WPS CLI 子命令：文档 -> word2pdf，表格 -> excel2pdf。
    dst 交给调用方指定（建议指向临时目录）——WPS CLI 遇到重名会自行改名，
    直接写用户目录容易留一堆 "(1)" 垃圾。

    表格还会做两件事：补「缩放到一页」（没配页面布局时），以及转换后
    实测文字是否压到框线——压到了就回到 xlsx 加宽对应列再转一遍。
    """
    suffix = src.suffix.lower()
    if suffix == ".pdf":
        return src
    sub = _CONVERT_CMD.get(suffix)
    if sub is None:
        raise ValueError(f"不支持的输入格式：{src.suffix}"
                         f"（支持 pdf、Word/WPS 文档、Excel/ET 表格）")

    if suffix in SHEET_SUFFIXES:
        src = _fit_sheet_to_page(src)   # 表格没配页面布局时，强制缩放到一页

    cli = find_wps_cli()
    if cli is None:
        raise RuntimeError("没找到 WPS 的 kwpsconvert.exe，请确认已安装 WPS Office")

    dst = dst or Path(tempfile.mkdtemp(prefix="label_")) / f"{src.stem}.pdf"
    pdf = _run_wps(cli, sub, src, dst, timeout)

    if suffix in SHEET_SUFFIXES:
        for rnd in range(2):                     # 最多修正两轮
            try:
                doc = pymupdf.open(str(pdf))
                hits: list[dict] = []
                seen: set[str] = set()
                for page in doc:
                    for h in _text_overflows(page):
                        if h["text"] not in seen:
                            seen.add(h["text"])
                            hits.append(h)
                doc.close()
            except Exception:
                break
            if not hits:
                break
            got = _widen_columns(src, hits)
            if got is None:
                if note is not None:
                    note.append(f"有 {len(hits)} 处文字贴边，但没匹配到可调整的列")
                break
            src, notes = got
            pdf = _run_wps(cli, "excel2pdf", src,
                           dst.with_name(f"{dst.stem}_w{rnd + 2}.pdf"), timeout)
            if note is not None:
                note.append(f"列宽不够，已自动加宽（{'；'.join(notes)}）")
    return pdf


# --------------------------------------------------------------------------- #
# 2. PDF -> 精确毫米尺寸
# --------------------------------------------------------------------------- #
def measure_ink(page, dpi: int = INK_DPI) -> "pymupdf.Rect":
    """量出页面真实墨迹范围（pt）。

    必须走像素：get_text/get_drawings 会漏掉表格框线之类的矢量线。
    """
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    bbox = img.point(lambda v: 255 if v < INK_THRESHOLD else 0).getbbox()
    if bbox is None:
        return page.rect
    k = 72.0 / dpi
    return pymupdf.Rect(bbox[0] * k, bbox[1] * k, bbox[2] * k, bbox[3] * k)


def crop_geometry(
    src_pdf: Path,
    size: tuple[float, float] = DEFAULT_SIZE,
    pad: float = 3.0,
    margin: float = 3.0,
    fit: str = "contain",
    page: int = 0,
) -> dict:
    """算出指定页会被怎样裁切（单位 pt），给 GUI 的「裁剪预览」画框用。"""
    width, height = size
    src = pymupdf.open(str(src_pdf))
    page = max(0, min(page, src.page_count - 1))
    pg = src[page]
    ink = measure_ink(pg)
    clip = pymupdf.Rect(ink.x0 - pad * MM, ink.y0 - pad * MM,
                        ink.x1 + pad * MM, ink.y1 + pad * MM) & pg.rect
    safe = pymupdf.Rect(margin * MM, margin * MM,
                        (width - margin) * MM, (height - margin) * MM)
    scale = min(safe.width / clip.width, safe.height / clip.height) if fit == "contain" \
        else 1.0
    info = {"page": pg.rect, "ink": ink, "clip": clip, "index": page,
            "page_mm": (pg.rect.width / MM, pg.rect.height / MM),
            "ink_mm": (ink.width / MM, ink.height / MM),
            "keep_mm": (clip.width / MM, clip.height / MM),
            "scale": scale}
    src.close()
    return info


def parse_pages(text: str | None, total: int) -> list[int] | None:
    """把 "1,3,5" / "2-4" / "3-" 解析成 0 基页索引；空串或 None = 全部页。

    也接受中文逗号、全角空格。越界与重复都静默丢掉；一个有效页都没有就报错。
    """
    if text is None or not str(text).strip():
        return None
    raw = str(text).replace("，", ",").replace("、", ",").replace(" ", "")
    picked: list[int] = []
    try:
        for part in raw.split(","):
            if not part:
                continue
            if "-" in part:
                a, _, b = part.partition("-")
                start = int(a) if a.strip() else 1
                end = int(b) if b.strip() else total
                picked.extend(range(start, end + 1))
            else:
                picked.append(int(part))
    except ValueError:
        raise ValueError(f"页范围「{text}」格式不对，应形如 1,3,5 或 2-4") from None
    ordered = [p - 1 for p in picked if 1 <= p <= total]
    seen: list[int] = []
    for idx in ordered:
        if idx not in seen:
            seen.append(idx)
    if not seen:
        raise ValueError(
            f"页范围「{text}」在本文件里没有有效页（本文件共 {total} 页）。"
            f"把「页范围」清空 = 打印全部页，或填 1-{total} 之间的页码，"
            f"如 1,3 或 2-3。")
    return seen


def build_label_pdf(
    src_pdf: Path,
    dst_pdf: Path | None = None,
    size: tuple[float, float] = DEFAULT_SIZE,
    pad: float = 3.0,
    margin: float = 3.0,
    fit: str = "contain",
    pages: list[int] | None = None,
) -> dict:
    """把源 PDF 的每一页各铺成一张 size(mm) 的标签页。

    多页源就出多页成品（一页 = 一张标签）；单页源行为与以前一致。

    pad    : 裁切窗相对墨迹再外扩多少 mm
    margin : 成品页面四周留多少 mm 安全边
    fit    : contain=等比缩放到安全区内居中；none=原尺寸居中（超出部分裁掉）
    pages  : 只处理这些页（0 基），默认全部；每页各量各的墨迹
    """
    width, height = size
    # 成品名是固定派生名（源名+尺寸），直接覆盖自己上一轮的产物，避免堆 (2)(3)
    dst_pdf = Path(dst_pdf) if dst_pdf else src_pdf.with_name(
        f"{src_pdf.stem}_{width:g}x{height:g}.pdf"
    )

    src = pymupdf.open(str(src_pdf))
    if src.page_count < 1:
        raise ValueError("源 PDF 没有页面")
    indexes = list(range(src.page_count)) if pages is None else list(pages)

    safe = pymupdf.Rect(margin * MM, margin * MM,
                        (width - margin) * MM, (height - margin) * MM)
    out = pymupdf.open()
    per_page: list[dict] = []
    for idx in indexes:
        page = src[idx]
        ink = measure_ink(page)
        clip = pymupdf.Rect(
            ink.x0 - pad * MM, ink.y0 - pad * MM,
            ink.x1 + pad * MM, ink.y1 + pad * MM
        ) & page.rect
        if fit == "contain":
            scale = min(safe.width / clip.width, safe.height / clip.height)
            tw, th = clip.width * scale, clip.height * scale
            x0 = safe.x0 + (safe.width - tw) / 2
            y0 = safe.y0 + (safe.height - th) / 2
        else:  # none：1:1，居中，越界即被页面裁掉
            tw, th = clip.width, clip.height
            x0 = (width * MM - tw) / 2
            y0 = (height * MM - th) / 2
        target = pymupdf.Rect(x0, y0, x0 + tw, y0 + th)

        newpage = out.new_page(width=width * MM, height=height * MM)
        newpage.show_pdf_page(target, src, idx, clip=clip, keep_proportion=True)
        per_page.append({
            "index": idx,
            "source_size_mm": (page.rect.width / MM, page.rect.height / MM),
            "ink_mm": (ink.width / MM, ink.height / MM),
            "keep_mm": (clip.width / MM, clip.height / MM),
            "scale": (target.width / clip.width) if clip.width else 1.0,
        })

    out.save(str(dst_pdf), deflate=True, garbage=3)
    out.close()
    src.close()

    first = per_page[0]
    return {
        "pdf": dst_pdf,
        "page_mm": (width, height),
        "page_count": len(per_page),
        "pages": per_page,
        "source_size_mm": first["source_size_mm"],
        "ink_mm": first["ink_mm"],
        "keep_mm": first["keep_mm"],
        "scale": first["scale"],
    }


# --------------------------------------------------------------------------- #
# 3. 打印（ctypes + GDI，按 DEVMODE 精确对位）
# --------------------------------------------------------------------------- #
class DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD),
        ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD),
        ("dmOrientation", ctypes.c_short),
        ("dmPaperSize", ctypes.c_short),
        ("dmPaperLength", ctypes.c_short),
        ("dmPaperWidth", ctypes.c_short),
        ("dmScale", ctypes.c_short),
        ("dmCopies", ctypes.c_short),
        ("dmDefaultSource", ctypes.c_short),
        ("dmPrintQuality", ctypes.c_short),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD),
        ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD),
        ("dmNup", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD),
        ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD),
        ("dmMediaType", wintypes.DWORD),
        ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD),
        ("dmReserved2", wintypes.DWORD),
        ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class DOCINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_int),
        ("lpszDocName", wintypes.LPCWSTR),
        ("lpszOutput", wintypes.LPCWSTR),
        ("lpszDatatype", wintypes.LPCWSTR),
        ("fwType", wintypes.DWORD),
    ]


_gdi32 = ctypes.WinDLL("gdi32")
_winspool = ctypes.WinDLL("winspool.drv")

_winspool.DocumentPropertiesW.restype = wintypes.LONG
_winspool.DocumentPropertiesW.argtypes = [
    wintypes.HWND, wintypes.HANDLE, wintypes.LPCWSTR,
    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
]
_winspool.EnumPrintersW.restype = wintypes.BOOL
_winspool.EnumPrintersW.argtypes = [
    wintypes.DWORD, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
]
_winspool.OpenPrinterW.restype = wintypes.BOOL
_winspool.OpenPrinterW.argtypes = [
    wintypes.LPCWSTR, ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p,
]
_winspool.ClosePrinter.restype = wintypes.BOOL
_winspool.ClosePrinter.argtypes = [wintypes.HANDLE]
_winspool.EnumJobsW.restype = wintypes.BOOL
_winspool.EnumJobsW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
]
_winspool.SetJobW.restype = wintypes.BOOL
_winspool.SetJobW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
]
_gdi32.CreateDCW.restype = wintypes.HDC
_gdi32.CreateDCW.argtypes = [
    wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
]
_gdi32.GetDeviceCaps.restype = ctypes.c_int
_gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
_gdi32.StartDocW.restype = ctypes.c_int
_gdi32.StartDocW.argtypes = [wintypes.HDC, ctypes.POINTER(DOCINFOW)]
# HDC 是 64 位指针：这几个不声明 argtypes 的话 ctypes 会按 32 位 int 传参，
# 指针值高位非零时直接 OverflowError —— 能不能跑通全看运气。
_gdi32.StartPage.restype = ctypes.c_int
_gdi32.StartPage.argtypes = [wintypes.HDC]
_gdi32.EndPage.restype = ctypes.c_int
_gdi32.EndPage.argtypes = [wintypes.HDC]
_gdi32.EndDoc.restype = ctypes.c_int
_gdi32.EndDoc.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.StretchDIBits.restype = ctypes.c_int
_gdi32.StretchDIBits.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.DWORD,
]

DM_OUT_BUFFER = 0x0002
DM_IN_BUFFER = 0x0008
# DEVMODE 字段标志（wingdi.h 标准值，写错驱动会静默忽略对应字段）
DM_ORIENTATION = 0x0001
DM_PAPERSIZE = 0x0002
DM_PAPERLENGTH = 0x0004
DM_PAPERWIDTH = 0x0008
DM_COPIES = 0x0100
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0020

CAP_HORZRES, CAP_VERTRES = 8, 10
CAP_LOGPIXELSX, CAP_LOGPIXELSY = 88, 90
CAP_PHYSICALOFFSETX, CAP_PHYSICALOFFSETY = 112, 113


def list_printers() -> list[str]:
    """枚举本机打印机（含网络打印机）。"""
    flags = 0x02 | 0x04  # LOCAL | CONNECTIONS
    level = 4            # PRINTER_INFO_4：只要名字，结构最省
    needed = wintypes.DWORD(0)
    returned = wintypes.DWORD(0)
    _winspool.EnumPrintersW(flags, None, level, None, 0,
                            ctypes.byref(needed), ctypes.byref(returned))
    if needed.value == 0:
        return []
    buf = ctypes.create_string_buffer(needed.value)
    if not _winspool.EnumPrintersW(flags, None, level, buf, needed.value,
                                   ctypes.byref(needed), ctypes.byref(returned)):
        return []
    # 结构里的 LPWSTR 是绝对地址，需要减去缓冲区基址换成偏移
    return _parse_printer_info4(buf.raw, returned.value, ctypes.addressof(buf))


def _parse_printer_info4(raw: bytes, count: int, base: int) -> list[str]:
    """PRINTER_INFO_4 { LPWSTR pPrinterName; LPWSTR pServerName; DWORD Attributes; }"""
    import struct

    names = []
    stride = 24  # 8 + 8 + 4，补齐到 8 字节对齐
    for i in range(count):
        name_ptr = struct.unpack_from("<Q", raw, i * stride)[0]
        if base < name_ptr < base + len(raw):
            names.append(_read_wstr(raw, name_ptr - base))
    return names


def _read_wstr(raw: bytes, offset: int) -> str:
    end = offset
    while raw[end:end + 2] not in (b"\x00\x00", b""):
        end += 2
    return raw[offset:end].decode("utf-16-le", "replace")


# JOB_INFO_1W 在 x64 下的布局：JobId@0，pDocument@32，pStatus@48，步长 96
_JOB1_STRIDE, _JOB1_DOC, _JOB1_STATUS = 96, 32, 48
JOB_CONTROL_DELETE = 2


def queued_jobs(printer: str) -> list[tuple[int, str, str]]:
    """返回该打印机队列里的 [(job_id, 文档名, 状态字符串)]。

    spooler 接受了任务不等于打出来了：卡在渲染时任务会一直停在队列里。
    """
    import struct

    handle = wintypes.HANDLE()
    if not _winspool.OpenPrinterW(printer, ctypes.byref(handle), None):
        return []
    try:
        needed = wintypes.DWORD(0)
        returned = wintypes.DWORD(0)
        _winspool.EnumJobsW(handle, 0, 0xFFFFFFFF, 1, None, 0,
                            ctypes.byref(needed), ctypes.byref(returned))
        if needed.value == 0:
            return []
        buf = ctypes.create_string_buffer(needed.value)
        if not _winspool.EnumJobsW(handle, 0, 0xFFFFFFFF, 1, buf, needed.value,
                                   ctypes.byref(needed), ctypes.byref(returned)):
            return []
        base = ctypes.addressof(buf)
        raw = buf.raw
        jobs = []
        for i in range(returned.value):
            off = i * _JOB1_STRIDE
            job_id = struct.unpack_from("<I", raw, off)[0]
            doc_ptr = struct.unpack_from("<Q", raw, off + _JOB1_DOC)[0]
            st_ptr = struct.unpack_from("<Q", raw, off + _JOB1_STATUS)[0]
            doc = _read_wstr(raw, doc_ptr - base) if base < doc_ptr < base + len(raw) else ""
            status = _read_wstr(raw, st_ptr - base) if base < st_ptr < base + len(raw) else ""
            jobs.append((job_id, doc, status))
        return jobs
    finally:
        _winspool.ClosePrinter(handle)


def cancel_job(printer: str, job_id: int) -> bool:
    """尝试从队列里删掉一个任务（卡死的任务往往删不掉，需要重启打印服务）。"""
    handle = wintypes.HANDLE()
    if not _winspool.OpenPrinterW(printer, ctypes.byref(handle), None):
        return False
    try:
        return bool(_winspool.SetJobW(handle, job_id, 0, None, JOB_CONTROL_DELETE))
    finally:
        _winspool.ClosePrinter(handle)


def _read_devmode(printer: str):
    """读出驱动默认 DEVMODE，返回 (buf, 表单宽mm, 表单长mm)。

    必须原样保留 dmDriverExtra：EPSON 驱动的私有设置区有 18KB，清零会交给
    驱动一个残缺的 DEVMODE —— 实测后果是 spooler 在渲染线程里死锁，任务
    永远停在 Spooling，打印机毫无反应。

    注意：EPSON 驱动**忽略** dmPaperWidth/dmPaperLength 覆盖（命名自定义
    表单优先），纸张形态只能以驱动里配置的为准，这里只负责如实读出来。
    """
    size = _winspool.DocumentPropertiesW(None, None, printer, None, None, 0)
    if size < 0:
        raise RuntimeError(f"无法读取 {printer} 的 DEVMODE")
    header = ctypes.sizeof(DEVMODEW)
    buf = ctypes.create_string_buffer(max(size, header) + 4096)
    dm = ctypes.cast(buf, ctypes.POINTER(DEVMODEW)).contents
    dm.dmSize = header
    dm.dmDriverExtra = max(0, size - header)
    if _winspool.DocumentPropertiesW(None, None, printer, buf, None, DM_OUT_BUFFER) < 0:
        raise RuntimeError(f"无法载入 {printer} 的默认设置")
    return buf, dm.dmPaperWidth / 10.0, dm.dmPaperLength / 10.0


def _set_orientation(printer: str, buf, landscape: bool) -> None:
    """在 DEVMODE 上只设打印方向与份数，再让驱动校验合并。

    不写 dmPaperWidth/dmPaperLength：实测该驱动对命名表单忽略这两个字段
    （写了也不生效），形态以驱动配置为准，避免"以为设了其实没设"的错觉。
    """
    dm = ctypes.cast(buf, ctypes.POINTER(DEVMODEW)).contents
    dm.dmOrientation = 2 if landscape else 1
    dm.dmFields |= DM_ORIENTATION
    dm.dmCopies = 1
    dm.dmFields |= DM_COPIES
    if _winspool.DocumentPropertiesW(
        None, None, printer, buf, buf, DM_IN_BUFFER | DM_OUT_BUFFER
    ) < 0:
        raise RuntimeError(f"{printer} 不接受这些打印设置"
                           f"（{'横向' if landscape else '纵向'}）")


def _to_bgr_bottomup(pix) -> tuple[bytes, int]:
    """PyMuPDF Pixmap -> 24bpp 自底向上 BGR + 4 字节行对齐（StretchDIBits 要求）。"""
    samples, w, h, n = pix.samples, pix.width, pix.height, pix.n
    src_stride = w * n
    out_stride = (w * 3 + 3) & ~3
    rows = []
    for y in range(h - 1, -1, -1):
        base = y * src_stride
        row = bytearray(out_stride)
        j = 0
        for x in range(w):
            p = base + x * n
            row[j] = samples[p + 2]
            row[j + 1] = samples[p + 1]
            row[j + 2] = samples[p]
            j += 3
        rows.append(bytes(row))
    return b"".join(rows), out_stride


def _wait_drained(printer: str, doc_name: str, timeout: float, interval: float = 0.4):
    """等自己的任务离开队列。spooler 收下任务 ≠ 真的打出来了。"""
    import time

    started = time.time()
    stuck: list[tuple[int, str, str]] = []
    while True:
        mine = [j for j in queued_jobs(printer) if doc_name in j[1]]
        if not mine:
            return True, time.time() - started, []
        stuck = mine
        if time.time() - started >= timeout:
            return False, time.time() - started, stuck
        time.sleep(interval)


def print_pdf(
    pdf: Path,
    printer: str = DEFAULT_PRINTER,
    size: tuple[float, float] = DEFAULT_SIZE,
    copies: int = 1,
    dpi: int = 360,
    job_name: str | None = None,
    wait_seconds: float = 25.0,
) -> dict:
    """把 PDF 第一页 1:1 打到标签机。

    打印方向**从驱动实际纸张形态推导**，不按标签宽高猜：
    表单 = 标签原样（如 105×87）→ 纵向；表单 = 标签旋转（如 106×210）
    → 横向。表单与标签两个方向都对不上时直接报错并给出改法，绝不乱打
    （实测教训：猜错方向会把 105×87 的内容旋转 90° 送进 87×105 的页面，
    墨迹横跨两张标签的间隙）。
    送印前再校验一次可打印区，与标签尺寸不符同样中止。
    """
    width, height = size
    buf, form_w, form_l = _read_devmode(printer)
    if abs(form_w - width) <= 1.5 and abs(form_l - height) <= 1.5:
        landscape = False
    elif abs(form_w - height) <= 1.5 and abs(form_l - width) <= 1.5:
        landscape = True
    else:
        raise RuntimeError(
            f"驱动的自定义纸张是 {form_w:g}×{form_l:g}mm，与标签 "
            f"{width:g}×{height:g}mm 不匹配。请到打印机属性里把自定义纸张改成 "
            f"{width:g}×{height:g} 或 {height:g}×{width:g}，或改用与该纸张匹配的标签规格。"
        )
    _set_orientation(printer, buf, landscape)
    name = job_name or pdf.stem

    doc = pymupdf.open(str(pdf))
    page_total = doc.page_count
    if page_total < 1:
        doc.close()
        raise ValueError("成品 PDF 没有页面")

    hdc = _gdi32.CreateDCW(None, printer, None, buf)
    if not hdc:
        doc.close()
        raise RuntimeError(f"无法创建 {printer} 的打印上下文")

    try:
        lpx = _gdi32.GetDeviceCaps(hdc, CAP_LOGPIXELSX)
        horz = _gdi32.GetDeviceCaps(hdc, CAP_HORZRES)
        vert = _gdi32.GetDeviceCaps(hdc, CAP_VERTRES)
        ox = _gdi32.GetDeviceCaps(hdc, CAP_PHYSICALOFFSETX)
        oy = _gdi32.GetDeviceCaps(hdc, CAP_PHYSICALOFFSETY)

        # 送印前最后一道闸：可打印区必须和标签尺寸对得上（容差 2.5mm 边距）
        horz_mm, vert_mm = horz / lpx * INCH_MM, vert / lpx * INCH_MM
        if abs(horz_mm - width) > 2.5 or abs(vert_mm - height) > 2.5:
            raise RuntimeError(
                f"可打印区 {horz_mm:.1f}×{vert_mm:.1f}mm 与标签 {width:g}×{height:g}mm "
                f"不符（驱动纸张 {form_w:g}×{form_l:g}mm · "
                f"{'横向' if landscape else '纵向'}）—— 已中止，未送印。"
                f"请检查打印机属性里的自定义纸张设置。"
            )

        info = DOCINFOW()
        info.cbSize = ctypes.sizeof(DOCINFOW)
        info.lpszDocName = name
        if _gdi32.StartDocW(hdc, ctypes.byref(info)) <= 0:
            raise ctypes.WinError()

        # 一页渲染一次、连打 copies 张；逐页处理，多页 PDF 也不会一次性占满内存
        for pno in range(page_total):
            pix = doc[pno].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
            bits, _ = _to_bgr_bottomup(pix)
            # 居中到可打印区；画布比可打印区大时只裁掉外侧白边
            x0 = ox + (horz - pix.width) // 2
            y0 = oy + (vert - pix.height) // 2

            bmi = (BITMAPINFOHEADER * 1)()
            bmi[0].biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi[0].biWidth = pix.width
            bmi[0].biHeight = pix.height
            bmi[0].biPlanes = 1
            bmi[0].biBitCount = 24
            bmi[0].biCompression = 0
            bmi[0].biSizeImage = len(bits)

            cbuf = ctypes.create_string_buffer(bits, len(bits))
            for _ in range(max(1, copies)):
                if _gdi32.StartPage(hdc) <= 0:
                    raise ctypes.WinError()
                drawn = _gdi32.StretchDIBits(
                    hdc, x0, y0, pix.width, pix.height, 0, 0, pix.width, pix.height,
                    ctypes.cast(cbuf, ctypes.c_void_p), ctypes.byref(bmi[0]),
                    DIB_RGB_COLORS, SRCCOPY,
                )
                if drawn <= 0:
                    raise ctypes.WinError()
                if _gdi32.EndPage(hdc) <= 0:
                    raise ctypes.WinError()
        if _gdi32.EndDoc(hdc) <= 0:
            raise ctypes.WinError()
    finally:
        _gdi32.DeleteDC(hdc)
        doc.close()

    # EndDoc 成功只说明 spooler 收下了任务，不代表打得出来
    drained, waited, stuck = _wait_drained(
        printer, name, max(wait_seconds, page_total * copies * 3.0)
    )
    result = {
        "printer": printer,
        "copies": max(1, copies),
        "pages": page_total,
        "form_mm": (round(form_w, 1), round(form_l, 1)),
        "orientation": "landscape" if landscape else "portrait",
        "printable_mm": (horz / dpi * INCH_MM, vert / dpi * INCH_MM),
        "offset_px": (ox, oy),
        "dpi": dpi,
        "document": name,
        "drained": drained,
        "wait_seconds": round(waited, 1),
        "stuck": stuck,
    }
    if not drained:
        result["cancelled"] = all(cancel_job(printer, job[0]) for job in stuck)
    return result


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_size(text: str) -> tuple[float, float]:
    for sep in ("x", "X", "*", "×", ","):
        if sep in text:
            w, h = text.split(sep, 1)
            return float(w), float(h)
    raise argparse.ArgumentTypeError("尺寸格式应为 210x106")


def run_one(
    src: Path,
    size: tuple[float, float],
    printer: str,
    copies: int,
    pad: float,
    margin: float,
    fit: str,
    out_pdf: Path | None,
    do_print: bool,
    dpi: int,
    keep_pdf: bool = False,
    log=print,
    pages: str = "",
) -> dict:
    log(f"[1/3] 读取/转换：{src.name}")
    if src.suffix.lower() == ".pdf":
        pdf = src
    else:
        work = Path(tempfile.mkdtemp(prefix="label_print_"))
        note: list[str] = []
        pdf = convert_to_pdf(src, work / f"{src.stem}.pdf", note=note)
        for msg in note:
            log(f"      {msg}")
        if keep_pdf:
            kept = unique_path(src.with_suffix(".pdf"))
            shutil.copy2(pdf, kept)
            log(f"      -> {kept}")
        else:
            log(f"      -> 已转 PDF（临时）")

    log("[2/3] 裁切缩放")
    # 成品落在源文件旁边（中间 PDF 在临时目录里），同名直接覆盖上一轮产物
    if out_pdf is None:
        out_pdf = src.with_name(f"{src.stem}_{size[0]:g}x{size[1]:g}.pdf")
    probe = pymupdf.open(str(pdf))
    total_pages = probe.page_count
    probe.close()
    page_list = parse_pages(pages, total_pages)
    info = build_label_pdf(pdf, out_pdf, size, pad=pad, margin=margin, fit=fit,
                           pages=page_list)
    pages_n = info["page_count"]
    log(f"      源页 {info['source_size_mm'][0]:.2f}×{info['source_size_mm'][1]:.2f}mm，"
        f"墨迹 {info['ink_mm'][0]:.2f}×{info['ink_mm'][1]:.2f}mm，"
        f"缩放 {info['scale']:.4f}")
    picked = "" if page_list is None else \
        "  选的页 " + ",".join(str(i + 1) for i in page_list)
    log(f"      成品 {info['pdf']}  页面 {size[0]:g}×{size[1]:g}mm"
        + (f"  共 {pages_n} 页（一页一张标签）" if pages_n > 1 else "")
        + picked)

    if do_print:
        total = pages_n * max(1, copies)
        log(f"[3/3] 打印 {total} 张（{pages_n} 页 × {copies}）-> {printer}")
        res = print_pdf(info["pdf"], printer, size, copies, dpi)
        log(f"      纸张形态 {res['form_mm'][0]:g}×{res['form_mm'][1]:g}mm · "
            f"{'横向' if res['orientation'] == 'landscape' else '纵向'} · "
            f"可打印区 {res['printable_mm'][0]:.2f}×{res['printable_mm'][1]:.2f}mm")
        if res["drained"]:
            log(f"      已送印，{res['wait_seconds']}s 内离开打印队列")
        else:
            status = res["stuck"][0][2] if res["stuck"] else "未知"
            log(f"      × 任务仍卡在打印队列（状态：{status}）—— 打印机没有接收")
            if res.get("cancelled"):
                log("        已取消该任务，请检查打印机是否在线、纸张是否装好")
            else:
                log("        任务删不掉（打印服务卡住），需重启 Print Spooler 服务")
        info["print"] = res
    else:
        log("[3/3] 跳过打印（--no-print）")
    return info


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="label_print",
        description="Word/Excel/PDF 标签 → 转换 → 裁切 → 打印（EPSON TM-C3520）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("inputs", nargs="*", type=Path,
                    help="docx/xlsx/pdf 等文件，可多个")
    ap.add_argument("-s", "--size", type=parse_size, default=DEFAULT_SIZE,
                    help="成品页面尺寸 mm，如 210x106（默认 210x106）")
    ap.add_argument("-p", "--printer", default=DEFAULT_PRINTER, help="打印机名称")
    ap.add_argument("-n", "--copies", type=int, default=1, help="打印份数，默认 1")
    ap.add_argument("--pad", type=float, default=3.0, help="裁切窗相对墨迹外扩 mm，默认 3")
    ap.add_argument("--margin", type=float, default=3.0, help="页面四周安全边 mm，默认 3")
    ap.add_argument("--fit", choices=("contain", "none"), default="contain",
                    help="contain=等比缩放居中（默认）；none=原尺寸居中")
    ap.add_argument("-o", "--output", type=Path, help="成品 PDF 路径（仅单文件时可用）")
    ap.add_argument("--dpi", type=int, default=360, help="送印分辨率，默认 360")
    ap.add_argument("--keep-pdf", action="store_true",
                    help="把转换出的 PDF 也存一份到源文件旁边（默认只留裁切后的成品）")
    ap.add_argument("-P", "--pages", default="",
                    help="只打其中几页：1,3,5 或 2-4；留空 = 全部页")
    ap.add_argument("--no-print", action="store_true", help="只出 PDF 不打印")
    ap.add_argument("--gui", action="store_true", help="打开图形界面")
    ap.add_argument("--list-printers", action="store_true", help="列出打印机后退出")
    args = ap.parse_args(argv)

    if args.list_printers:
        for name in list_printers():
            print(name)
        return 0

    if args.gui or not args.inputs:
        try:
            from label_print_gui import launch
        except ImportError as exc:  # pragma: no cover
            print(f"图形界面不可用（{exc}）；请改用命令行：label_print.py 文件.docx")
            return 2
        launch(default_files=args.inputs, size=args.size, printer=args.printer)
        return 0

    if args.output and len(args.inputs) > 1:
        ap.error("-o/--output 只能配合单个输入文件使用")

    failures = 0
    for src in args.inputs:
        if not src.exists():
            print(f"× 找不到文件：{src}")
            failures += 1
            continue
        try:
            run_one(src, args.size, args.printer, args.copies, args.pad,
                    args.margin, args.fit, args.output, not args.no_print,
                    args.dpi, keep_pdf=args.keep_pdf, pages=args.pages)
        except Exception as exc:  # 单个文件失败不影响其余
            print(f"× {src.name}：{exc}")
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
