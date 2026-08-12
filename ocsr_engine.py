"""
OCSR 引擎 — 化学结构图 → SMILES 识别。

支持两层 fallback:
  1. DECIMER (本地) — 深度学习 OCSR，准确率最高
  2. Gemini Vision (云端) — 作为 DECIMER 失败时的兜底方案

SMILES 输出可进一步用 RDKit 验证化学合理性。
"""
import io
import time
import traceback
from pathlib import Path
from typing import Optional


class OCSREngine:
    """化学结构识别引擎。"""

    def __init__(self, gemini_api_key: str = "", gemini_model: str = "gemini-2.5-pro"):
        """
        Args:
            gemini_api_key: Gemini API Key（用于 fallback）
            gemini_model: Gemini 模型名
        """
        self.gemini_api_key = gemini_api_key
        self.gemini_model = gemini_model
        self._decimer_available = None  # 延迟检测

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

        # 1. 尝试 DECIMER
        if self._check_decimer():
            result = self._recognize_decimer(image_bytes)
            if result["smiles"]:
                result["elapsed_seconds"] = time.time() - start
                return result

        # 2. Fallback: Gemini Vision
        if self.gemini_api_key:
            result = self._recognize_gemini(image_bytes, scheme_info)
            result["elapsed_seconds"] = time.time() - start
            return result

        # 3. 全部失败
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
            crop["ocsr_method"] = r["method"]
            crop["ocsr_confidence"] = r["confidence"]
            crop["ocsr_error"] = r.get("error")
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

    def _recognize_gemini(
        self, image_bytes: bytes, scheme_info: Optional[dict] = None
    ) -> dict:
        """用 Gemini Vision 识别结构图。"""
        try:
            import google.generativeai as genai
            import base64

            genai.configure(api_key=self.gemini_api_key)

            b64 = base64.b64encode(image_bytes).decode("utf-8")

            model = genai.GenerativeModel(
                model_name=self.gemini_model,
                generation_config={"temperature": 0.1, "max_output_tokens": 512},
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

            response = model.generate_content([
                prompt,
                {"mime_type": "image/png", "data": b64},
            ])

            text = response.text.strip()
            
            # 解析 Gemini 响应
            import re
            reactant_match = re.search(r'REACTANT:\s*(\S+)', text)
            product_match = re.search(r'PRODUCT:\s*(\S+)', text)

            reactant = reactant_match.group(1) if reactant_match else None
            product = product_match.group(1) if product_match else None

            if reactant or product:
                full_smiles = f"{reactant}>>{product}" if reactant and product else (reactant or product)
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
