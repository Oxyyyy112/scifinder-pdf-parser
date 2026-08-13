"""
OCSR 引擎 — 化学结构图 → SMILES 识别。

支持三种策略（OCSR_MODE）:
  gemini_first  — Gemini 识别全部结构图（区分反应物/产物），DECIMER 兜底
  decimer_first — DECIMER (本地) 优先，失败时 Gemini Vision 兜底
  gemini_only   — 仅用 Gemini Vision

SMILES 输出可进一步用 RDKit 验证化学合理性。
"""
import io
import time
import traceback
from pathlib import Path
from typing import Optional


class OCSREngine:
    """化学结构识别引擎。"""

    VALID_MODES = ("gemini_first", "decimer_first", "gemini_only")

    def __init__(
        self,
        gemini_api_key: str = "",
        gemini_model: str = "gemini-2.5-pro",
        gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/",
        mode: str = "gemini_first",
        gemini_call_interval: float = 0.0,
    ):
        """
        Args:
            gemini_api_key: Gemini API Key（为空则跳过 Gemini）
            gemini_model: Gemini 模型名（通过 OpenAI 兼容接口调用）
            gemini_base_url: OpenAI 兼容接口地址（默认 Google 官方端点，可配置任意兼容代理）
            mode: 识别策略
                gemini_first  - Gemini 识别全部结构图（区分反应物/产物），DECIMER 兜底
                decimer_first - DECIMER 优先，失败时才用 Gemini 兜底（旧行为）
                gemini_only   - 仅用 Gemini，不调用 DECIMER
            gemini_call_interval: Gemini 两次调用间最小间隔（秒），防限流
        """
        self.gemini_api_key = gemini_api_key
        self.gemini_model = gemini_model
        self.gemini_base_url = gemini_base_url
        self.mode = mode if mode in self.VALID_MODES else "gemini_first"
        self.gemini_call_interval = max(0.0, gemini_call_interval)
        self._decimer_available = None  # 延迟检测
        self._last_gemini_call_ts = 0.0

    # ----------------------------------------------------------
    # 主入口
    # ----------------------------------------------------------

    def recognize(
        self, image_bytes: bytes, scheme_info: Optional[dict] = None
    ) -> dict:
        """识别结构图中的化学结构，返回 SMILES。

        Args:
            image_bytes: PNG 图片字节
            scheme_info: 可选的 Scheme 信息（{scheme_number, page, ...}）

        Returns:
            {
                "smiles": str | None,         # SMILES 字符串
                "reactant_smiles": str | None, # 反应物（如果可区分）
                "product_smiles": str | None,  # 产物（如果可区分）
                "method": str,                 # "decimer" | "gemini_vision" | "failed"
                "confidence": float,           # 0.0 - 1.0
                "error": str | None,
                "elapsed_seconds": float,
            }
        """
        start = time.time()

        if self.mode == "gemini_only":
            # 仅 Gemini，不调用 DECIMER
            result = self._recognize_gemini(image_bytes, scheme_info)
            result["elapsed_seconds"] = time.time() - start
            return result

        if self.mode == "gemini_first":
            # Gemini 参与全部结构图识别（可区分反应物/产物）
            if self.gemini_api_key:
                result = self._recognize_gemini(image_bytes, scheme_info)
                if result["smiles"]:
                    result["elapsed_seconds"] = time.time() - start
                    return result
                gemini_error = result.get("error") or "no structures identified"
            else:
                gemini_error = "GEMINI_API_KEY not configured"

            # Gemini 失败/未配置 -> DECIMER 兜底
            if self._check_decimer():
                result = self._recognize_decimer(image_bytes)
                if gemini_error:
                    result["warning"] = f"gemini: {gemini_error}"
                result["elapsed_seconds"] = time.time() - start
                return result

            return {
                "smiles": None,
                "reactant_smiles": None,
                "product_smiles": None,
                "method": "failed",
                "confidence": 0.0,
                "error": f"Gemini failed ({gemini_error}) and DECIMER unavailable",
                "elapsed_seconds": time.time() - start,
            }

        # decimer_first（旧行为，向后兼容）：DECIMER 优先，失败时 Gemini 兜底
        if self._check_decimer():
            result = self._recognize_decimer(image_bytes)
            if result["smiles"]:
                result["elapsed_seconds"] = time.time() - start
                return result

        if self.gemini_api_key:
            result = self._recognize_gemini(image_bytes, scheme_info)
            result["elapsed_seconds"] = time.time() - start
            return result

        # 全部失败
        return {
            "smiles": None,
            "reactant_smiles": None,
            "product_smiles": None,
            "method": "failed",
            "confidence": 0.0,
            "error": "No OCSR method available (DECIMER not installed, no Gemini key)",
            "elapsed_seconds": time.time() - start,
        }

    def recognize_batch(self, crops: list[dict]) -> list[dict]:
        """批量识别多个结构图。

        Args:
            crops: [{"image_bytes": ..., "scheme_number": ..., ...}, ...]

        Returns:
            每个 crop 附加 recognize 结果的列表
        """
        results = []
        for crop in crops:
            r = self.recognize(
                crop["image_bytes"],
                scheme_info={"scheme_number": crop.get("scheme_number"), "page": crop.get("page")},
            )
            crop["smiles"] = r["smiles"]
            crop["reactant_smiles"] = r.get("reactant_smiles")
            crop["product_smiles"] = r.get("product_smiles")
            crop["ocsr_method"] = r["method"]
            crop["ocsr_confidence"] = r["confidence"]
            crop["ocsr_error"] = r.get("error")
            crop["ocsr_warning"] = r.get("warning")
            results.append(crop)
        return results

    # ----------------------------------------------------------
    # DECIMER 识别
    # ----------------------------------------------------------

    def _check_decimer(self) -> bool:
        """检查 DECIMER 是否可用（不缓存运行时错误）。"""
        try:
            from DECIMER import predict_SMILES
            return True
        except ImportError:
            return False

    def _recognize_decimer(self, image_bytes: bytes) -> dict:
        """用 DECIMER 识别结构图。"""
        import tempfile
        try:
            from DECIMER import predict_SMILES

            # DECIMER 需要文件路径，存临时文件
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp.write(image_bytes)
                tmp_path = tmp.name

            smiles = predict_SMILES(tmp_path)

            # 清理临时文件
            try:
                Path(tmp_path).unlink()
            except Exception:
                pass

            if smiles and len(smiles) > 2:
                return {
                    "smiles": smiles,
                    "reactant_smiles": None,  # DECIMER 不区分反应物/产物
                    "product_smiles": None,
                    "method": "decimer",
                    "confidence": 0.9,
                    "error": None,
                }
            else:
                return {
                    "smiles": None,
                    "reactant_smiles": None,
                    "product_smiles": None,
                    "method": "decimer",
                    "confidence": 0.0,
                    "error": "DECIMER returned empty/invalid SMILES",
                }

        except Exception as e:
            return {
                "smiles": None,
                "reactant_smiles": None,
                "product_smiles": None,
                "method": "decimer",
                "confidence": 0.0,
                "error": f"DECIMER error: {str(e)[:200]}",
            }

    # ----------------------------------------------------------
    # Gemini Vision Fallback
    # ----------------------------------------------------------

    def _throttle_gemini(self):
        """Gemini 调用限速（避免触发每分钟请求数限制）。"""
        if self.gemini_call_interval > 0:
            elapsed = time.time() - self._last_gemini_call_ts
            if elapsed < self.gemini_call_interval:
                time.sleep(self.gemini_call_interval - elapsed)
            self._last_gemini_call_ts = time.time()

    def _recognize_gemini(
        self, image_bytes: bytes, scheme_info: Optional[dict] = None
    ) -> dict:
        """用 Gemini Vision 识别结构图（OpenAI 兼容接口）。"""
        self._throttle_gemini()
        try:
            import base64
            import re
            from openai import OpenAI

            b64 = base64.b64encode(image_bytes).decode("utf-8")

            client = OpenAI(
                api_key=self.gemini_api_key,
                base_url=self.gemini_base_url,
            )

            prompt = """Identify the chemical reaction in this structure diagram.
Return ONLY the SMILES strings for:
1. The reactant(s) — everything left of the reaction arrow
2. The product(s) — everything right of the reaction arrow

Format your response as a single line:
REACTANT: <SMILES>
PRODUCT: <SMILES>

If you cannot identify the structures, respond with:
UNKNOWN"""

            response = client.chat.completions.create(
                model=self.gemini_model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {"url": "data:image/png;base64," + b64},
                            },
                        ],
                    }
                ],
                temperature=0.1,
                max_tokens=512,
            )

            text = (response.choices[0].message.content or "").strip()

            # 解析响应
            reactant_match = re.search(r'REACTANT:\s*(\S+)', text)
            product_match = re.search(r'PRODUCT:\s*(\S+)', text)

            reactant = reactant_match.group(1) if reactant_match else None
            product = product_match.group(1) if product_match else None

            if reactant or product:
                full_smiles = (
                    f"{reactant}>>{product}"
                    if reactant and product
                    else (reactant or product)
                )
                return {
                    "smiles": full_smiles,
                    "reactant_smiles": reactant,
                    "product_smiles": product,
                    "method": "gemini_vision",
                    "confidence": 0.7,
                    "error": None,
                }
            else:
                return {
                    "smiles": None,
                    "reactant_smiles": None,
                    "product_smiles": None,
                    "method": "gemini_vision",
                    "confidence": 0.0,
                    "error": f"Gemini could not identify structures: {text[:200]}",
                }

        except Exception as e:
            return {
                "smiles": None,
                "reactant_smiles": None,
                "product_smiles": None,
                "method": "gemini_vision",
                "confidence": 0.0,
                "error": f"Gemini error: {str(e)[:200]}",
            }

    # ----------------------------------------------------------
    # SMILES 验证（RDKit）
    # ----------------------------------------------------------

    @staticmethod
    def validate_smiles(smiles: str) -> bool:
        """用 RDKit 验证 SMILES 的化学合理性。"""
        try:
            from rdkit import Chem
            mol = Chem.MolFromSmiles(smiles)
            return mol is not None
        except ImportError:
            # RDKit 未安装，跳过验证
            return bool(smiles and len(smiles) > 2)
        except Exception:
            return False

    @staticmethod
    def canonicalize_smiles(smiles: str) -> Optional[str]:
        """将 SMILES 转换为标准形式。"""
        try:
            from rdkit import Chem
            mol = Chem.MolFromSmiles(smiles)
            if mol:
                return Chem.MolToSmiles(mol, canonical=True)
        except ImportError:
            return smiles
        except Exception:
            return None
        return None
