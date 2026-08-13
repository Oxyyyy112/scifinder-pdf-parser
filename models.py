"""
数据模型：SQLAlchemy ORM 模型 + Pydantic 校验模型。

数据库表：
  - schemes          Scheme 级信息
  - reactions        反应实例
  - reaction_conditions  反应条件（试剂/催化剂/溶剂/温度/时间）
  - literature       文献引用
  - extraction_log   提取日志（用于追踪和校验）
"""
import json
from datetime import datetime
from typing import Optional
from sqlmodel import SQLModel, Field, Relationship


# ============================================================
# SQLAlchemy / SQLModel ORM 表
# ============================================================

class Scheme(SQLModel, table=True):
    __tablename__ = "schemes"

    id: Optional[int] = Field(default=None, primary_key=True)
    scheme_number: int = Field(index=True, description="Scheme 编号，如 1, 2, 3...")
    reaction_count: int = Field(default=0, description="该 Scheme 下声明的 reaction 数量")
    overall_yield: Optional[str] = Field(default=None, description="Scheme 总产率，如 '73-100%'")
    overall_steps: Optional[int] = Field(default=None, description="Scheme 总步骤数")
    description: Optional[str] = Field(default=None, description="Scheme 描述文本")
    page_start: int = Field(description="Scheme 开始的页码")
    page_end: Optional[int] = Field(default=None, description="Scheme 结束的页码")
    raw_json: Optional[str] = Field(default=None, description="模型返回的原始 JSON（用于回溯）")
    created_at: datetime = Field(default_factory=datetime.utcnow)

    reactions: list["Reaction"] = Relationship(back_populates="scheme", sa_relationship_kwargs={"cascade": "all, delete-orphan"})


class Reaction(SQLModel, table=True):
    __tablename__ = "reactions"

    id: Optional[int] = Field(default=None, primary_key=True)
    scheme_id: Optional[int] = Field(default=None, foreign_key="schemes.id", index=True)
    cas_registry_id: Optional[str] = Field(default=None, index=True, description="CAS 登记号，如 '31-614-CAS-26108037'")
    yield_: Optional[str] = Field(default=None, description="产率，如 '100%', '73-100%'")
    steps: Optional[int] = Field(default=None, description="步骤数")
    reactants_text: Optional[str] = Field(default=None, description="反应物（从结构图识别，文本描述）")
    products_text: Optional[str] = Field(default=None, description="产物（从结构图识别，文本描述）")
    reactants_en: Optional[str] = Field(default=None, description="反应物英文名，多个用 ; 分隔")
    reactants_zh: Optional[str] = Field(default=None, description="反应物中文名，多个用 ; 分隔")
    products_en: Optional[str] = Field(default=None, description="产物英文名，多个用 ; 分隔")
    products_zh: Optional[str] = Field(default=None, description="产物中文名，多个用 ; 分隔")
    page: int = Field(description="所在页码")
    has_structure_image: bool = Field(default=False, description="该页是否包含结构图")
    reactant_smiles: Optional[str] = Field(default=None, description="反应物 SMILES (来自 OCSR)")
    product_smiles: Optional[str] = Field(default=None, description="产物 SMILES (来自 OCSR)")
    ocsr_method: Optional[str] = Field(default=None, description="OCSR 方法: decimer | gemini_vision")
    ocsr_confidence: Optional[float] = Field(default=None, description="OCSR 置信度 0-1")
    notes: Optional[str] = Field(default=None, description="备注/补充信息")
    raw_json: Optional[str] = Field(default=None, description="模型返回的原始 JSON（用于回溯）")
    created_at: datetime = Field(default_factory=datetime.utcnow)

    scheme: Optional[Scheme] = Relationship(back_populates="reactions")
    conditions: list["ReactionCondition"] = Relationship(back_populates="reaction", sa_relationship_kwargs={"cascade": "all, delete-orphan"})
    literature: Optional["Literature"] = Relationship(back_populates="reaction", sa_relationship_kwargs={"cascade": "all, delete-orphan"})
    equation: Optional["ReactionEquation"] = Relationship(back_populates="reaction", sa_relationship_kwargs={"cascade": "all, delete-orphan"})


class ReactionCondition(SQLModel, table=True):
    __tablename__ = "reaction_conditions"

    id: Optional[int] = Field(default=None, primary_key=True)
    reaction_id: Optional[int] = Field(default=None, foreign_key="reactions.id", index=True)
    step_number: Optional[str] = Field(default=None, description="步骤编号，如 '1.1', '1.2'")
    reagents: Optional[str] = Field(default=None, description="试剂，逗号分隔")
    catalysts: Optional[str] = Field(default=None, description="催化剂，逗号分隔")
    solvents: Optional[str] = Field(default=None, description="溶剂，逗号分隔")
    temperature: Optional[str] = Field(default=None, description="温度条件，如 'rt', '120 °C', 'reflux'")
    time: Optional[str] = Field(default=None, description="时间条件，如 '2 h', 'overnight'")
    other: Optional[str] = Field(default=None, description="其他条件（如 pH、压力等）")
    raw_text: Optional[str] = Field(default=None, description="原始条件文本")

    reaction: Optional[Reaction] = Relationship(back_populates="conditions")


class Literature(SQLModel, table=True):
    __tablename__ = "literature"

    id: Optional[int] = Field(default=None, primary_key=True)
    reaction_id: Optional[int] = Field(default=None, foreign_key="reactions.id", index=True, unique=True)
    title: Optional[str] = Field(default=None, description="文献标题")
    authors: Optional[str] = Field(default=None, description="作者")
    journal: Optional[str] = Field(default=None, description="期刊名")
    year: Optional[int] = Field(default=None, description="出版年")
    volume: Optional[str] = Field(default=None, description="卷号")
    pages: Optional[str] = Field(default=None, description="页码")
    doi: Optional[str] = Field(default=None, description="DOI（如有）")
    raw_text: Optional[str] = Field(default=None, description="原始文献文本")

    reaction: Optional[Reaction] = Relationship(back_populates="literature")


class ReactionEquation(SQLModel, table=True):
    """合并 reactions（SMILES）与 reaction_conditions（条件）的完整化学反应式。"""

    __tablename__ = "reaction_equations"

    id: Optional[int] = Field(default=None, primary_key=True)
    reaction_id: int = Field(foreign_key="reactions.id", index=True, unique=True)
    equation: str = Field(description="完整化学反应式文本，如 'A + B (reagents; solvent; T) >> C'")
    equation_zh: str = Field(description="中文化学反应式，如 '苯甲醛 (哌啶; 吡啶; 回流) >> 肉桂酸'")
    reactant_smiles: Optional[str] = Field(default=None, description="反应物 SMILES")
    product_smiles: Optional[str] = Field(default=None, description="产物 SMILES")
    conditions_summary: Optional[str] = Field(default=None, description="反应条件摘要（按步骤）")
    created_at: datetime = Field(default_factory=datetime.utcnow)

    reaction: Optional["Reaction"] = Relationship(back_populates="equation")


class ExtractionLog(SQLModel, table=True):
    """提取过程日志，用于追踪每批处理的成功/失败情况。"""
    __tablename__ = "extraction_log"

    id: Optional[int] = Field(default=None, primary_key=True)
    batch_number: int = Field(index=True, description="批次号")
    page_start: int = Field(description="起始页码")
    page_end: int = Field(description="结束页码")
    status: str = Field(default="pending", description="状态: pending | success | partial | failed")
    schemes_found: int = Field(default=0)
    reactions_found: int = Field(default=0)
    error_message: Optional[str] = Field(default=None)
    raw_response: Optional[str] = Field(default=None, description="LLM 原始响应")
    model_used: Optional[str] = Field(default=None)
    tokens_used: Optional[int] = Field(default=None)
    duration_seconds: Optional[float] = Field(default=None)
    created_at: datetime = Field(default_factory=datetime.utcnow)


# ============================================================
# Pydantic 校验模型（用于 LLM 响应验证）
# ============================================================
from pydantic import BaseModel, Field as PydField


class LiteraturePD(BaseModel):
    title: Optional[str] = None
    authors: Optional[str] = None
    journal: Optional[str] = None
    year: Optional[int] = None
    volume: Optional[str] = None
    pages: Optional[str] = None
    doi: Optional[str] = None


class ConditionPD(BaseModel):
    step_number: Optional[str] = None
    reagents: list[str] = []
    catalysts: list[str] = []
    solvents: list[str] = []
    temperature: Optional[str] = None
    time: Optional[str] = None
    other: Optional[str] = None


class ReactionPD(BaseModel):
    cas_registry_id: Optional[str] = None
    yield_: Optional[str] = PydField(default=None, alias="yield")
    steps: Optional[int] = None
    reactants: list[str] = []      # 从结构图识别出的反应物名称
    products: list[str] = []       # 从结构图识别出的产物名称
    reactant_smiles: Optional[str] = None   # 视觉识别：反应物 SMILES（箭头左侧）
    product_smiles: Optional[str] = None    # 视觉识别：产物 SMILES（箭头右侧）
    reactants_en: Optional[str] = None      # 反应物英文名，多个用 ; 分隔
    reactants_zh: Optional[str] = None      # 反应物中文名，多个用 ; 分隔
    products_en: Optional[str] = None       # 产物英文名，多个用 ; 分隔
    products_zh: Optional[str] = None       # 产物中文名，多个用 ; 分隔
    conditions: list[ConditionPD] = []
    literature: Optional[LiteraturePD] = None
    page: int
    notes: Optional[str] = None

    class Config:
        populate_by_name = True


class SchemePD(BaseModel):
    scheme_number: int
    reaction_count: Optional[int] = None
    overall_yield: Optional[str] = None
    overall_steps: Optional[int] = None
    description: Optional[str] = None
    page_start: int
    page_end: Optional[int] = None
    reactions: list[ReactionPD] = []


class BatchResultPD(BaseModel):
    """单批提取结果的结构。"""
    batch_page_start: int
    batch_page_end: int
    schemes: list[SchemePD] = []
    warnings: list[str] = []


# ============================================================
# Pydantic 校验模型（基于 analysis 脚本从 PDF 文本提取）
# 用于 LLM 提取结果的交叉校验参考
# ============================================================

class PDFTextRef(BaseModel):
    """从 PDF 文本层提取的参考数据，用于校验 LLM 结果。"""
    page: int
    scheme_numbers: list[int] = []
    cas_registry_ids: list[str] = []
    literature_titles: list[str] = []
    raw_text_snippet: Optional[str] = None
