"""
配置管理：从 .env 文件和环境变量加载配置。
"""
import os
from pathlib import Path
from dotenv import load_dotenv

# 加载 .env 文件（项目根目录）
load_dotenv(Path(__file__).parent / ".env")


class Config:
    """应用配置，所有值从环境变量读取，提供合理默认值。"""

    # --- 提取模式 ---
    # gemini_fullpage: 整页视觉端到端（更准确、更贵、更慢，需 GEMINI_API_KEY）
    # ocsr_deepseek  : OCSR 裁剪识别 + DeepSeek 文本解析（更快、更便宜）
    EXTRACTION_MODE: str = os.getenv("EXTRACTION_MODE", "gemini_fullpage").strip().lower()

    # --- LLM Provider ---
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "deepseek").strip().lower()

    # --- Gemini ---
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-pro")
    # Gemini 服务地址（OpenAI 兼容接口，默认 Google 官方端点，可配置任意兼容代理）
    GEMINI_BASE_URL: str = os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")

    # --- OCSR 结构识别策略 ---
    # gemini_first : Gemini 识别全部结构图（可区分反应物/产物），DECIMER 兜底（推荐）
    # decimer_first: DECIMER 优先（旧行为），失败时才用 Gemini 兜底
    # gemini_only  : 仅用 Gemini，不调用 DECIMER
    OCSR_MODE: str = os.getenv("OCSR_MODE", "gemini_first").strip().lower()
    # Gemini 两次调用间的最小间隔（秒），遇到 429 限流时调大，如 1.0
    GEMINI_CALL_INTERVAL: float = float(os.getenv("GEMINI_CALL_INTERVAL", "0.0"))

    # --- OpenAI ---
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o")

    # --- DeepSeek ---
    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    # --- 路径 ---
    PDF_PATH: str = os.getenv("PDF_PATH", "document/1.pdf")
    DATABASE_PATH: str = os.getenv("DATABASE_PATH", "data/reactions.db")

    # --- 处理参数 ---
    PAGES_PER_BATCH: int = int(os.getenv("PAGES_PER_BATCH", "5"))
    RENDER_DPI: int = int(os.getenv("RENDER_DPI", "200"))
    API_CALL_INTERVAL: float = float(os.getenv("API_CALL_INTERVAL", "2.0"))
    MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "5"))
    RESUME_BATCH: int = int(os.getenv("RESUME_BATCH", "1"))

    @classmethod
    def validate(cls) -> list[str]:
        """校验配置完整性，返回错误信息列表。"""
        errors = []
        if cls.LLM_PROVIDER == "gemini" and not cls.GEMINI_API_KEY:
            errors.append("GEMINI_API_KEY 未设置，请在 .env 中配置")
        elif cls.LLM_PROVIDER == "openai" and not cls.OPENAI_API_KEY:
            errors.append("OPENAI_API_KEY 未设置，请在 .env 中配置")
        elif cls.LLM_PROVIDER == "deepseek" and not cls.DEEPSEEK_API_KEY:
            errors.append("DEEPSEEK_API_KEY 未设置，请在 .env 中配置")
        if cls.LLM_PROVIDER not in ("gemini", "openai", "deepseek"):
            errors.append(f"不支持的 LLM_PROVIDER: {cls.LLM_PROVIDER}，仅支持 gemini / openai / deepseek")

        if cls.EXTRACTION_MODE not in ("gemini_fullpage", "ocsr_deepseek"):
            errors.append(
                f"不支持的 EXTRACTION_MODE: {cls.EXTRACTION_MODE}，"
                "仅支持 gemini_fullpage / ocsr_deepseek"
            )

        if cls.OCSR_MODE not in ("gemini_first", "decimer_first", "gemini_only"):
            errors.append(
                f"不支持的 OCSR_MODE: {cls.OCSR_MODE}，"
                "仅支持 gemini_first / decimer_first / gemini_only"
            )
        if cls.OCSR_MODE in ("gemini_first", "gemini_only") and not cls.GEMINI_API_KEY:
            errors.append("OCSR_MODE 需要 Gemini 参与，但 GEMINI_API_KEY 未设置，请在 .env 中配置")

        pdf_path = Path(cls.PDF_PATH)
        if not pdf_path.exists():
            errors.append(f"PDF 文件不存在: {cls.PDF_PATH}")

        if cls.PAGES_PER_BATCH < 1:
            errors.append("PAGES_PER_BATCH 必须 >= 1")

        return errors


config = Config()


def apply_extraction_mode(mode: str) -> None:
    """按提取模式设置 LLM_PROVIDER（供 .env 启动和 CLI --mode 共用）。

    gemini_fullpage — 整页视觉端到端：PDF 整页发给 Gemini 直接输出结构化 JSON
                      （更准确、更贵、更慢，需 GEMINI_API_KEY）
    ocsr_deepseek   — OCSR 裁剪识别 + DeepSeek 文本解析
                      （更快、更便宜，SMILES 完整度略低）
    """
    mapping = {
        "gemini_fullpage": "gemini",
        "ocsr_deepseek": "deepseek",
    }
    if mode not in mapping:
        raise ValueError(f"不支持的 EXTRACTION_MODE: {mode}，仅支持 gemini_fullpage / ocsr_deepseek")
    config.EXTRACTION_MODE = mode
    config.LLM_PROVIDER = mapping[mode]


# 启动时按 .env 的 EXTRACTION_MODE 应用（无效值留给 validate 报错）
try:
    apply_extraction_mode(config.EXTRACTION_MODE)
except ValueError:
    pass
