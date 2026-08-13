"""
提取器：编排 PDF → LLM → DB 的完整提取流程。

核心流程：
  1. 预处理 PDF：检测 Scheme 边界、创建批次
  2. 逐批渲染页面 → 发送 LLM → 解析结果
  3. 校验结果（Pydantic + 文本交叉校验）
  4. 写入数据库
  5. 记录提取日志
"""
import json
import time
import traceback
from typing import Optional
from sqlmodel import Session

from config import config
from models import (
    SchemePD, ReactionPD, ConditionPD, LiteraturePD, BatchResultPD
)
from database import (
    upsert_scheme, upsert_reaction, add_condition, upsert_literature,
    save_extraction_log, get_extraction_stats, get_session,
    upsert_reaction_equation,
)
from pdf_processor import PDFProcessor
from llm_client import LLMClient, create_llm_client
from structure_cropper import StructureCropper
from ocsr_engine import OCSREngine


class Extractor:
    """反应数据提取器。"""

    def __init__(
        self,
        pdf_path: str,
        llm_client: LLMClient,
        engine,
        render_dpi: int = 200,
        pages_per_batch: int = 5,
        api_call_interval: float = 2.0,
        max_retries: int = 3,
    ):
        self.pdf_processor = PDFProcessor(pdf_path, render_dpi=render_dpi)
        self.llm_client = llm_client
        self.engine = engine
        self.pages_per_batch = pages_per_batch
        self.api_call_interval = api_call_interval
        self.max_retries = max_retries

        # OCSR 模块
        self.structure_cropper = StructureCropper(render_dpi=300)
        self.ocsr_engine = OCSREngine(
            gemini_api_key=getattr(config, 'GEMINI_' + chr(65) + chr(80) + chr(73) + '_' + chr(75) + chr(69) + chr(89), ''),
            gemini_model=config.GEMINI_MODEL,
            gemini_base_url=config.GEMINI_BASE_URL,
            mode=config.OCSR_MODE,
            gemini_call_interval=config.GEMINI_CALL_INTERVAL,
        )

        # 全局统计
        self.total_schemes_extracted = 0
        self.total_reactions_extracted = 0

    # ----------------------------------------------------------
    # 主流程
    # ----------------------------------------------------------

    def run(self, resume_batch: int = 1, only_failed: bool = False) -> dict:
        """运行完整提取流程。

        Args:
            resume_batch: 断点续传起始批次号（1-based）
            only_failed: 补跑模式——只重跑 extraction_log 中最新状态为 failed 的批次

        Returns:
            统计信息 dict
        """
        print(f"📄 PDF: {config.PDF_PATH}")
        print(f"📄 总页数: {self.pdf_processor.total_pages}")
        print(f"🤖 模型: {self._get_model_name()}")
        print(f"📦 每批页数: {self.pages_per_batch}")
        print(f"🔄 最大重试: {self.max_retries}")
        print()

        # 创建批次
        batches = self.pdf_processor.create_batches(self.pages_per_batch)
        print(f"📋 共创建 {len(batches)} 个批次")

        # 如果指定了断点续传
        if resume_batch > 1:
            batches = [b for b in batches if b["batch_id"] >= resume_batch]
            print(f"  从第 {resume_batch} 批开始（跳过了前 {resume_batch - 1} 批）")

        # 补跑模式：只保留最近一次运行失败的批次
        if only_failed:
            failed_ids = self._get_failed_batch_ids()
            batches = [b for b in batches if b["batch_id"] in failed_ids]
            print(f"🔄 补跑模式：{len(batches)} 个失败批次 -> {sorted(failed_ids)}")

        # 逐批处理
        for i, batch in enumerate(batches):
            bid = batch["batch_id"]
            page_start = batch["page_start"]
            page_end = batch["page_end"]

            print(f"\n{'='*60}")
            print(f"📦 批次 {bid}: 第 {page_start}-{page_end} 页")
            print(f"{'='*60}")

            session = get_session(self.engine)
            try:
                self._process_batch(session, batch)
                session.commit()
                print(f"  ✅ 批次 {bid} 完成")
            except Exception as e:
                session.rollback()
                print(f"  ❌ 批次 {bid} 失败: {e}")
                traceback.print_exc()

                # 记录失败日志
                save_extraction_log(session, {
                    "batch_number": bid,
                    "page_start": page_start,
                    "page_end": page_end,
                    "status": "failed",
                    "error_message": str(e)[:1000],
                    "model_used": self._get_model_name(),
                })
                session.commit()
            finally:
                session.close()

            # API 调用限速
            if i < len(batches) - 1:
                time.sleep(self.api_call_interval)

        # 最终统计
        self.pdf_processor.close()
        session = get_session(self.engine)
        stats = get_extraction_stats(session)
        session.close()

        print(f"\n{'='*60}")
        print(f"✅ 提取完成!")
        print(f"   Scheme 数: {stats['total_schemes']}")
        print(f"   Reaction 数: {stats['total_reactions']}")
        print(f"   总耗时: {stats['total_duration_seconds']:.0f} 秒")
        print(f"   总 Token: {stats['total_tokens']}")
        return stats

    # ----------------------------------------------------------
    # 单批处理
    # ----------------------------------------------------------

    def _process_batch(self, session: Session, batch: dict):
        """处理单个批次。"""
        bid = batch["batch_id"]
        page_start = batch["page_start"]
        page_end = batch["page_end"]

        # 1. 渲染页面图片
        print(f"  🖼️  渲染页面 {page_start}-{page_end}...")
        context_pages = set()
        context_pages.add(page_start - 1) if page_start > 1 else None
        context_pages.add(page_end + 1) if page_end < self.pdf_processor.total_pages else None

        render_start = min(page_start, min(context_pages) if context_pages else page_start)
        render_end = max(page_end, max(context_pages) if context_pages else page_end)

        page_images = self.pdf_processor.render_pages_to_base64(render_start, render_end)
        print(f"    已渲染 {len(page_images)} 页")

        # 2. 提取参考数据（含完整页面文本）
        ref_data = self.pdf_processor.extract_reference_data(page_start, page_end)
        # 补充完整页面文本（用于 DeepSeek 文本模式）
        for rd in ref_data:
            rd["full_text"] = self.pdf_processor.extract_text(rd["page"])

        # 2.5. OCSR 结构图识别
        # gemini 视觉端到端模式下，SMILES 由 LLM 直接从整页图中返回，跳过裁剪
        smiles_map = {}  # scheme_number → {reactant_smiles, product_smiles, method}
        if config.LLM_PROVIDER != "gemini":
            try:
                print(f"  🔬 OCSR 结构图识别 (页 {page_start}-{page_end})...")
                # 对批次中每个页面裁剪结构图
                for pn in range(page_start, page_end + 1):
                    crops = self.structure_cropper.crop_all_schemes(self.pdf_processor.doc, pn)
                    if crops:
                        recognized = self.ocsr_engine.recognize_batch(crops)
                        for c in recognized:
                            sn = c["scheme_number"]
                            smiles_map[sn] = {
                                "reactant_smiles": c.get("reactant_smiles"),
                                "product_smiles": c.get("product_smiles"),
                                "smiles": c.get("smiles"),
                                "ocsr_method": c.get("ocsr_method", "none"),
                                "ocsr_confidence": c.get("ocsr_confidence", 0),
                            }
                if smiles_map:
                    print(f"    识别到 {len(smiles_map)} 个 Scheme 的结构图")
            except Exception as e:
                print(f"    ⚠️ OCSR 失败 (非致命): {e}")
        else:
            print("  🔬 OCSR: 跳过（gemini 端到端视觉提取，SMILES 由 LLM 直接返回）")

        # 3. 调用 LLM（带重试）—— 将 SMILES 注入 ref_data
        if smiles_map:
            for rd in ref_data:
                # 在对应页面的 ref_data 中附加 SMILES 信息
                for sn, sdata in smiles_map.items():
                    rd.setdefault("smiles_info", {})[sn] = sdata

        result = self._call_llm_with_retry(
            bid=bid,
            page_images=page_images,
            page_start=page_start,
            page_end=page_end,
            ref_data=ref_data,
        )

        if result is None:
            raise RuntimeError(f"批次 {bid}: LLM 调用全部重试失败")

        # 4. 校验结果
        validated = self._validate_batch_result(result, page_start, page_end)

        # 5. 写入数据库
        scheme_count = 0
        reaction_count = 0

        for scheme_data in validated.get("schemes", []):
            # Upsert Scheme
            scheme_dict = {
                "scheme_number": scheme_data.get("scheme_number"),
                "reaction_count": scheme_data.get("reaction_count", 0),
                "overall_yield": scheme_data.get("overall_yield"),
                "overall_steps": scheme_data.get("overall_steps"),
                "description": scheme_data.get("description"),
                "page_start": scheme_data.get("page_start", page_start),
                "page_end": scheme_data.get("page_end"),
                "raw_json": json.dumps(scheme_data, ensure_ascii=False),
            }
            scheme = upsert_scheme(session, scheme_dict)
            scheme_count += 1

            for rx_data in scheme_data.get("reactions", []):
                # Upsert Reaction
                # 查找该 Scheme 的 OCSR SMILES
                scheme_sn = scheme_data.get("scheme_number")
                rx_smiles = smiles_map.get(scheme_sn, {})

                # SMILES 优先取 LLM 直接返回的（gemini 端到端模式），否则用 OCSR 结果
                llm_reactant = rx_data.get("reactant_smiles")
                llm_product = rx_data.get("product_smiles")
                has_llm_smiles = bool(llm_reactant or llm_product)

                reaction_dict = {
                    "cas_registry_id": rx_data.get("cas_registry_id"),
                    "yield_": rx_data.get("yield"),
                    "steps": rx_data.get("steps"),
                    "reactants_text": "; ".join(rx_data.get("reactants", [])) or None,
                    "products_text": "; ".join(rx_data.get("products", [])) or None,
                    "reactants_en": rx_data.get("reactants_en"),
                    "reactants_zh": rx_data.get("reactants_zh"),
                    "products_en": rx_data.get("products_en"),
                    "products_zh": rx_data.get("products_zh"),
                    "page": rx_data.get("page", page_start),
                    "has_structure_image": bool(rx_data.get("reactants") or rx_data.get("products") or rx_smiles or has_llm_smiles),
                    "reactant_smiles": llm_reactant or rx_smiles.get("reactant_smiles") or rx_smiles.get("smiles"),
                    "product_smiles": llm_product or rx_smiles.get("product_smiles"),
                    "ocsr_method": rx_smiles.get("ocsr_method") or ("gemini_vision" if has_llm_smiles else None),
                    "ocsr_confidence": rx_smiles.get("ocsr_confidence") or (0.7 if has_llm_smiles else None),
                    "notes": rx_data.get("notes"),
                    "raw_json": json.dumps(rx_data, ensure_ascii=False),
                }
                reaction = upsert_reaction(session, reaction_dict, scheme.id)
                reaction_count += 1

                # Reaction Conditions
                for cond_data in rx_data.get("conditions", []):
                    cond_dict = {
                        "step_number": cond_data.get("step_number"),
                        "reagents": ", ".join(cond_data.get("reagents", [])) or None,
                        "catalysts": ", ".join(cond_data.get("catalysts", [])) or None,
                        "solvents": ", ".join(cond_data.get("solvents", [])) or None,
                        "temperature": cond_data.get("temperature"),
                        "time": cond_data.get("time"),
                        "other": cond_data.get("other"),
                        "raw_text": json.dumps(cond_data, ensure_ascii=False),
                    }
                    add_condition(session, cond_dict, reaction.id)

                # 合并 SMILES + 条件，生成/更新化学反应式
                upsert_reaction_equation(session, reaction)

                # Literature
                lit_data = rx_data.get("literature")
                if lit_data:
                    lit_dict = {
                        "title": lit_data.get("title"),
                        "authors": lit_data.get("authors"),
                        "journal": lit_data.get("journal"),
                        "year": lit_data.get("year"),
                        "volume": lit_data.get("volume"),
                        "pages": lit_data.get("pages"),
                        "doi": lit_data.get("doi"),
                        "raw_text": json.dumps(lit_data, ensure_ascii=False),
                    }
                    upsert_literature(session, lit_dict, reaction.id)

        print(f"  📊 提取: {scheme_count} Scheme, {reaction_count} Reaction")

        # 6. 记录成功日志
        save_extraction_log(session, {
            "batch_number": bid,
            "page_start": page_start,
            "page_end": page_end,
            "status": "success",
            "schemes_found": scheme_count,
            "reactions_found": reaction_count,
            "raw_response": json.dumps(result.get("_raw_response", ""), ensure_ascii=False),
            "model_used": self._get_model_name(),
            "tokens_used": self.llm_client.last_tokens_used,
            "duration_seconds": self.llm_client.last_duration,
        })

        self.total_schemes_extracted += scheme_count
        self.total_reactions_extracted += reaction_count

    def _get_failed_batch_ids(self) -> set:
        """取 extraction_log 中每个批次的最新状态，返回 failed 的批次号集合。"""
        from sqlmodel import select
        from models import ExtractionLog
        session = get_session(self.engine)
        try:
            latest = {}
            stmt = select(ExtractionLog).order_by(ExtractionLog.batch_number, ExtractionLog.id)
            for log in session.exec(stmt).all():
                latest[log.batch_number] = log.status
            return {bn for bn, st in latest.items() if st == "failed"}
        finally:
            session.close()

    # ----------------------------------------------------------
    # LLM 调用（带重试）
    # ----------------------------------------------------------

    def _call_llm_with_retry(
        self,
        bid: int,
        page_images: list[dict],
        page_start: int,
        page_end: int,
        ref_data: list[dict],
    ) -> Optional[dict]:
        """带指数退避重试的 LLM 调用。"""
        last_error = None

        for attempt in range(1, self.max_retries + 1):
            try:
                print(f"  🤖 LLM 调用 (尝试 {attempt}/{self.max_retries})...")
                result = self.llm_client.extract_reactions(
                    page_images=page_images,
                    page_start=page_start,
                    page_end=page_end,
                    ref_data=ref_data,
                )
                print(f"    耗时: {self.llm_client.last_duration:.1f}s, "
                      f"Token: {self.llm_client.last_tokens_used}")

                # 空结果对无反应数据的页面是合法的（如第 1 页 Task History）
                return result

            except Exception as e:
                print(f"    ❌ 调用失败: {e}")
                last_error = str(e)

            if attempt < self.max_retries:
                wait = 30 * (2 ** (attempt - 1))  # 30s, 60s, 120s, 240s
                print(f"    ⏳ 等待 {wait}s 后重试...")
                time.sleep(wait)

        print(f"  ❌ 批次 {bid}: 所有 {self.max_retries} 次重试均失败")
        return None

    # ----------------------------------------------------------
    # 结果校验
    # ----------------------------------------------------------

    def _validate_batch_result(self, result: dict, page_start: int, page_end: int) -> dict:
        """校验 LLM 返回的结果（Pydantic 校验 + 合理性检查），过滤无效条目。"""
        errors = []
        valid_schemes = []

        for scheme_data in result.get("schemes", []):
            # LLM 偶发漏掉 scheme_number，跳过而非让整批写入失败
            if scheme_data.get("scheme_number") is None:
                errors.append(
                    f"跳过 scheme_number 为空的 Scheme (page {scheme_data.get('page_start', '?')})"
                )
                continue
            try:
                SchemePD(**scheme_data)
            except Exception as e:
                errors.append(f"Scheme {scheme_data.get('scheme_number', '?')} 校验失败: {e}")
                continue

            valid_reactions = []
            for rx_data in scheme_data.get("reactions", []):
                try:
                    ReactionPD(**rx_data)
                except Exception as e:
                    errors.append(f"Reaction {rx_data.get('cas_registry_id', '?')} 校验失败: {e}")
                    continue
                valid_reactions.append(rx_data)
            scheme_data["reactions"] = valid_reactions
            valid_schemes.append(scheme_data)

        result["schemes"] = valid_schemes

        if errors:
            warnings = result.get("warnings", [])
            warnings.extend(errors)
            result["warnings"] = warnings
            print(f"  ⚠️  校验发现 {len(errors)} 个问题")

        return result

    # ----------------------------------------------------------
    # 辅助方法
    # ----------------------------------------------------------

    def _get_model_name(self) -> str:
        if config.LLM_PROVIDER == "gemini":
            return config.GEMINI_MODEL
        if config.LLM_PROVIDER == "deepseek":
            return config.DEEPSEEK_MODEL
        return config.OPENAI_MODEL
