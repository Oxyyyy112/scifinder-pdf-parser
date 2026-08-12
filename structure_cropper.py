"""
结构图裁剪模块 — 从 SciFinder PDF 页面中定位并裁剪化学结构图。

原理: wkhtmltopdf 将化学结构渲染为矢量路径（非独立图片对象）。
     通过分析文本块布局，找到 Scheme 标题上方的空白区域，
     渲染该区域为高 DPI PNG 供 OCSR 识别。

每个 Scheme 头部有一个反应式结构图，子 reaction 共享该结构图。
"""
import re
import io
from pathlib import Path
from typing import Optional
import fitz


class StructureCropper:
    """从 PDF 页面中裁剪化学结构图。"""

    def __init__(self, render_dpi: int = 300):
        """
        Args:
            render_dpi: 裁剪区域渲染分辨率（OCSR 需要清晰图片，建议 ≥300）
        """
        self.render_dpi = render_dpi

    # ----------------------------------------------------------
    # 主入口：找到页面中所有结构图并裁剪
    # ----------------------------------------------------------

    def crop_all_schemes(
        self, doc: fitz.Document, page_num: int
    ) -> list[dict]:
        """裁剪指定页面上所有 Scheme 的结构图。

        Returns:
            [
                {
                    "scheme_number": int,
                    "page": int,
                    "crop_bbox": (x0, y0, x1, y1),  # PDF 坐标
                    "image_bytes": bytes,              # PNG 数据
                    "width": int, "height": int,       # 像素尺寸
                },
                ...
            ]
        """
        page = doc[page_num - 1]
        text = page.get_text()
        blocks = page.get_text("dict")["blocks"]
        text_blocks = self._get_text_blocks(blocks)

        # 检测 Scheme 声明
        scheme_pattern = re.compile(
            r'Scheme\s+(\d+)\s*\((\d+)\s*Reactions?\)', re.IGNORECASE
        )
        results = []

        for m in scheme_pattern.finditer(text):
            scheme_num = int(m.group(1))
            scheme_rc = int(m.group(2))
            scheme_text = m.group(0)

            # 找 Scheme 标题的 y 坐标
            scheme_y = self._find_scheme_y(text_blocks, scheme_text, text, page.rect.height)

            if scheme_y is None:
                continue

            # 找结构图区域
            crop_bbox = self._find_structure_bbox(
                text_blocks, scheme_y, page.rect
            )

            if crop_bbox is None:
                continue

            # 渲染裁剪区域为图片
            img_bytes, w, h = self._render_crop(page, crop_bbox)

            results.append({
                "scheme_number": scheme_num,
                "reaction_count": scheme_rc,
                "page": page_num,
                "crop_bbox": crop_bbox,
                "image_bytes": img_bytes,
                "width": w,
                "height": h,
            })

        return results

    def crop_single_scheme(
        self, doc: fitz.Document, page_num: int, scheme_number: int
    ) -> Optional[dict]:
        """裁剪指定 Scheme 的结构图。"""
        all_crops = self.crop_all_schemes(doc, page_num)
        for c in all_crops:
            if c["scheme_number"] == scheme_number:
                return c
        return None

    # ----------------------------------------------------------
    # 内部方法
    # ----------------------------------------------------------

    def _get_text_blocks(self, blocks: list) -> list[dict]:
        """提取文本块并按 y 坐标排序。"""
        tb = []
        for b in blocks:
            if b["type"] != 0:
                continue
            x0, y0, x1, y1 = b["bbox"]
            lines_text = []
            for line in b["lines"]:
                txt = "".join(s["text"] for s in line["spans"])
                if txt.strip():
                    lines_text.append(txt.strip())
            tb.append({
                "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                "text": " ".join(lines_text),
            })
        tb.sort(key=lambda b: b["y0"])
        return tb

    def _find_scheme_y(
        self, text_blocks: list[dict], scheme_text: str,
        full_text: str, page_height: float
    ) -> Optional[float]:
        """找到 Scheme 标题文本的 y 坐标（顶部）。"""
        for b in text_blocks:
            if scheme_text in b["text"]:
                return b["y0"]
        # Fallback: 按字符位置估算
        pos = full_text.find(scheme_text)
        if pos >= 0:
            return pos / len(full_text) * page_height * 0.8
        return None

    def _find_structure_bbox(
        self, text_blocks: list[dict], scheme_y: float,
        page_rect: fitz.Rect
    ) -> Optional[tuple]:
        """找到 Scheme 标题附近的结构图区域。

        结构图可能位于：
        - Scheme 标题上方（标题与上一段之间的空白）
        - Scheme 标题内部（wkhtmltopdf 行内渲染）
        返回 (x0, y0, x1, y1) 或 None。
        """
        x0, x1 = 35, min(310, page_rect.width - 10)
        margin = 6

        # 策略 A: Scheme 标题上方区域
        prev_bottom = 0
        for b in text_blocks:
            if b["y0"] >= scheme_y - 5:
                break
            if b["x0"] < 310 and b["y1"] > prev_bottom:
                prev_bottom = b["y1"]

        y0_a = max(0, prev_bottom + margin)
        y1_a = max(y0_a + 20, scheme_y - margin)

        # 策略 B: 主要搜索区域 —— Scheme 标题下方
        # 实测发现 SciFinder PDF 的结构图在 Scheme 标题下方
        # 找左栏中 Scheme 标题后第一个真正的 reaction（CAS 登记号）
        next_top = page_rect.height
        for b in text_blocks:
            # 只考虑左栏文本块 (x0 < 310)，跳过右栏的描述/供应商文本
            if b["x0"] >= 310:
                continue
            if b["y0"] > scheme_y + 15 and b["y0"] < next_top:
                next_top = b["y0"]

        # 如果 next_top 太近（< 50pt），可能是同一文本块的换行
        # 用固定偏移量兜底
        if next_top - scheme_y < 50:
            next_top = min(scheme_y + 120, page_rect.height)

        y0_b = max(0, scheme_y + 5)
        y1_b = min(page_rect.height, next_top - 5)

        # 选较大的区域（上方 vs 下方）
        area_a = (y1_a - y0_a) if (y1_a - y0_a) >= 30 else 0
        area_b = y1_b - y0_b

        if area_b > area_a:
            return (x0, y0_b, x1, y1_b)
        elif area_a > 0:
            return (x0, y0_a, x1, y1_a)

        # 兜底：取标题附近
        return (x0, max(0, scheme_y - 30), x1, min(page_rect.height, scheme_y + 100))

    def _render_crop(
        self, page: fitz.Page, crop_bbox: tuple
    ) -> tuple[bytes, int, int]:
        """渲染指定区域为 PNG 字节。

        Returns (png_bytes, width_px, height_px).
        """
        x0, y0, x1, y1 = crop_bbox
        clip = fitz.Rect(x0, y0, x1, y1)

        mat = fitz.Matrix(self.render_dpi / 72, self.render_dpi / 72)
        pix = page.get_pixmap(matrix=mat, clip=clip)

        img_bytes = pix.tobytes("png")
        return img_bytes, pix.width, pix.height

    def save_crop(self, crop: dict, output_path: str):
        """将裁剪结果保存为文件（调试用）。"""
        Path(output_path).write_bytes(crop["image_bytes"])
