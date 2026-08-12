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

    # --- LLM Provider ---
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "deepseek").strip().lower()

    # --- Gemini ---
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-pro")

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
    MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "3"))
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
        elif cls.LLM_PROVIDER not in ("gemini", "openai", "deepseek"):
            errors.append(f"不支持的 LLM_PROVIDER: {cls.LLM_PROVIDER}，仅支持 gemini / openai / deepseek")

        pdf_path = Path(cls.PDF_PATH)
        if not pdf_path.exists():
            errors.append(f"PDF 文件不存在: {cls.PDF_PATH}")

        if cls.PAGES_PER_BATCH < 1:
            errors.append("PAGES_PER_BATCH 必须 >= 1")

        return errors


config = Config()
