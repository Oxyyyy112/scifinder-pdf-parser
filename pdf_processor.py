"""
PDF 预处理模块：渲染页面为图片、提取文本参考数据、检测 Scheme 边界。
"""
import re
import base64
import io
from pathlib import Path
from typing import Optional
import fitz  # pymupdf


class PDFProcessor:
    """PDF 文件处理器。"""

    def __init__(self, pdf_path: str, render_dpi: int = 200):
        self.pdf_path = Path(pdf_path)
        self.render_dpi = render_dpi
        self._doc: Optional[fitz.Document] = None

    @property
    def doc(self) -> fitz.Document:
        if self._doc is None:
            if not self.pdf_path.exists():
                raise FileNotFoundError(f"PDF 文件不存在: {self.pdf_path}")
            self._doc = fitz.open(str(self.pdf_path))
        return self._doc

    @property
    def total_pages(self) -> int:
        return self.doc.page_count

    def close(self):
        if self._doc:
            self._doc.close()
            self._doc = None

    # ----------------------------------------------------------
    # 页面渲染
    # ----------------------------------------------------------

    def render_page_to_base64(self, page_num: int) -> str:
        """将指定页渲染为 PNG 并返回 base64 字符串。

        Args:
            page_num: 页码（1-based）
        """
        page = self.doc[page_num - 1]
        mat = fitz.Matrix(self.render_dpi / 72, self.render_dpi / 72)
        pix = page.get_pixmap(matrix=mat)
        img_bytes = pix.tobytes("png")
        return base64.b64encode(img_bytes).decode("utf-8")

    def render_page_to_bytes(self, page_num: int) -> bytes:
        """将指定页渲染为 PNG 字节。"""
        page = self.doc[page_num - 1]
        mat = fitz.Matrix(self.render_dpi / 72, self.render_dpi / 72)
        pix = page.get_pixmap(matrix=mat)
        return pix.tobytes("png")

    def render_pages_to_base64(self, start_page: int, end_page: int) -> list[dict]:
        """将连续页码范围渲染为 base64 列表。

        Returns:
            list of {"page": int, "base64": str}
        """
        results = []
        for pn in range(start_page, end_page + 1):
            try:
                b64 = self.render_page_to_base64(pn)
                results.append({"page": pn, "base64": b64})
            except Exception as e:
                print(f"  [WARN] 页面 {pn} 渲染失败: {e}")
        return results

    # ----------------------------------------------------------
    # 文本提取（用于预分析和校验）
    # ----------------------------------------------------------

    def extract_text(self, page_num: int) -> str:
        """提取指定页的文本内容。"""
        page = self.doc[page_num - 1]
        return page.get_text()

    def extract_all_text(self) -> list[str]:
        """提取所有页面的文本，返回按页索引的列表。"""
        return [self.doc[pn].get_text() for pn in range(self.total_pages)]

    # ----------------------------------------------------------
    # Scheme 边界检测（基于文本模式匹配）
    # ----------------------------------------------------------

    @staticmethod
    def find_scheme_boundaries(all_text: list[str]) -> list[dict]:
        """从全部页面的文本中检测 Scheme 边界。

        返回每个 Scheme 的起始页和 reaction 数量等信息，
        用于指导分批策略。

        Returns:
            [
                {
                    "scheme_number": int,
                    "reaction_count": int,
                    "page_start": int,
                    "page_end": int | None,  # 如果跨页则为最后页
                    "overall_yield": str | None,
                    "overall_steps": int | None
                },
                ...
            ]
        """
        # 两步匹配：
        # 第一步：找到所有 "Scheme N (X Reactions)" 声明
        scheme_header_pattern = re.compile(
            r'Scheme\s+(\d+)\s*\((\d+)\s*Reactions?\)',
            re.IGNORECASE
        )
        # 第二步：在附近找 Steps/Yield 信息
        steps_yield_pattern = re.compile(
            r'Steps:\s*(\d+(?:-\d+)?)\s*Yield:\s*([\d.-]+%)',
            re.IGNORECASE
        )

        boundaries = []
        for pn, text in enumerate(all_text):
            page_num = pn + 1
            for m in scheme_header_pattern.finditer(text):
                scheme_num = int(m.group(1))
                reaction_count = int(m.group(2))

                # 在 Scheme 声明后的 200 字符内搜索 Steps/Yield
                nearby = text[m.end():m.end() + 200]
                sy_match = steps_yield_pattern.search(nearby)
                overall_steps = sy_match.group(1) if sy_match else None
                overall_yield = sy_match.group(2) if sy_match else None

                boundaries.append({
                    "scheme_number": scheme_num,
                    "reaction_count": reaction_count,
                    "page_start": page_num,
                    "page_end": page_num,  # 初始设为同页
                    "overall_steps": overall_steps,
                    "overall_yield": overall_yield,
                })

        # 计算每个 Scheme 的 page_end：下一个 Scheme 开始的前一页
        # 但至少保证 page_end >= page_start（处理同一页有多个 Scheme 的情况）
        for i, b in enumerate(boundaries):
            if i + 1 < len(boundaries):
                end = boundaries[i + 1]["page_start"] - 1
                b["page_end"] = max(b["page_start"], end)
            else:
                b["page_end"] = max(b["page_start"], len(all_text))

        return boundaries

    # ----------------------------------------------------------
    # 批次划分
    # ----------------------------------------------------------

    def create_batches(self, pages_per_batch: int = 5) -> list[dict]:
        """创建处理批次。

        策略：
        1. 先检测 Scheme 边界
        2. 按固定页数分批，尽量在 Scheme 边界对齐
        3. 每批前后各重叠 1 页作为上下文

        Returns:
            [{"batch_id": int, "page_start": int, "page_end": int}, ...]
        """
        all_text = self.extract_all_text()
        scheme_boundaries = self.find_scheme_boundaries(all_text)

        if not scheme_boundaries:
            # 无 Scheme 检测到，直接按页数分批
            return self._simple_batches(pages_per_batch)

        batches = []
        batch_id = 1

        # 策略：按 Scheme 的 page_start 为锚点分批
        # 遍历所有页面，在 Scheme 起始页处尽量对齐批次边界
        pos = 1
        sb_idx = 0

        while pos <= self.total_pages:
            # 找到下一个 Scheme 起始页（跳过已处理的）
            next_scheme_start = None
            for i in range(sb_idx, len(scheme_boundaries)):
                if scheme_boundaries[i]["page_start"] >= pos:
                    next_scheme_start = scheme_boundaries[i]["page_start"]
                    sb_idx = i
                    break

            # 计算本批结束页
            if next_scheme_start is not None and next_scheme_start > pos:
                # 在到达下一个 Scheme 之前有一个间隙，把这个间隙作为一批
                gap_end = next_scheme_start - 1
                batch_end = min(gap_end, pos + pages_per_batch - 1)
            else:
                batch_end = min(pos + pages_per_batch - 1, self.total_pages)

            batches.append({
                "batch_id": batch_id,
                "page_start": pos,
                "page_end": batch_end,
            })
            batch_id += 1
            pos = batch_end + 1

        # 添加上下文重叠：每批向前后扩展 1 页（用于渲染）
        for i, b in enumerate(batches):
            if i > 0:
                b["context_page_before"] = batches[i - 1]["page_end"]
            if i + 1 < len(batches):
                b["context_page_after"] = batches[i + 1]["page_start"]

        return batches

    def _simple_batches(self, pages_per_batch: int) -> list[dict]:
        """简单按固定页数分批（无 Scheme 检测信息时使用）。"""
        batches = []
        pos = 1
        bid = 1
        while pos <= self.total_pages:
            end = min(pos + pages_per_batch - 1, self.total_pages)
            batches.append({
                "batch_id": bid,
                "page_start": pos,
                "page_end": end,
            })
            bid += 1
            pos = end + 1
        return batches

    # ----------------------------------------------------------
    # 参考数据提取（用于校验 LLM 结果）
    # ----------------------------------------------------------

    def extract_reference_data(self, page_start: int, page_end: int) -> list[dict]:
        """提取指定页范围的参考数据。

        Returns:
            [{"page": int, "schemes": [...], "cas_ids": [...], "titles": [...]}, ...]
        """
        all_text = self.extract_all_text()
        results = []

        cas_pattern = re.compile(r'(\d{2,4}-\d{2,4}-CAS-\d+)')
        scheme_pattern = re.compile(r'Scheme\s+(\d+)')
        title_pattern = re.compile(r'^By:\s*(.+)$', re.MULTILINE)

        for pn in range(page_start - 1, min(page_end, self.total_pages)):
            text = all_text[pn]
            page_num = pn + 1

            results.append({
                "page": page_num,
                "schemes": [int(x) for x in scheme_pattern.findall(text)],
                "cas_ids": cas_pattern.findall(text),
                "titles": title_pattern.findall(text),
                "text_snippet": text[:500],
            })

        return results
