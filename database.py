"""
数据库初始化与 CRUD 操作。
使用 SQLite + SQLModel（SQLAlchemy ORM）。
"""
import json
from pathlib import Path
from datetime import datetime
from sqlmodel import SQLModel, Session, create_engine, select
from models import Scheme, Reaction, ReactionCondition, Literature, ExtractionLog, ReactionEquation


def init_database(db_path: str) -> Session:
    """初始化数据库，创建所有表，返回 Session 工厂。"""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{db_path}", echo=False)

    # 启用 WAL 模式提升并发性能
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(engine)
    _migrate_schema(engine)
    return engine


def _migrate_schema(engine):
    """轻量迁移：为已有数据库补充新增列（SQLite ALTER TABLE ADD COLUMN）。"""
    table_cols = {
        "reactions": {
            "reactants_en": "VARCHAR",
            "reactants_zh": "VARCHAR",
            "products_en": "VARCHAR",
            "products_zh": "VARCHAR",
        },
        "reaction_equations": {
            "equation_zh": "VARCHAR",
        },
    }
    with engine.connect() as conn:
        for table, new_cols in table_cols.items():
            existing = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()}
            for name, typ in new_cols.items():
                if name not in existing:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")


def get_session(engine) -> Session:
    return Session(engine)


# ============================================================
# Scheme CRUD
# ============================================================

def upsert_scheme(session: Session, scheme_data: dict) -> Scheme:
    """插入或更新 Scheme（按 scheme_number 去重）。"""
    stmt = select(Scheme).where(Scheme.scheme_number == scheme_data["scheme_number"])
    existing = session.exec(stmt).first()

    if existing:
        for key, value in scheme_data.items():
            if hasattr(existing, key) and value is not None:
                setattr(existing, key, value)
        scheme = existing
    else:
        scheme = Scheme(**scheme_data)

    session.add(scheme)
    session.flush()
    return scheme


def get_all_schemes(session: Session) -> list[Scheme]:
    return list(session.exec(select(Scheme).order_by(Scheme.scheme_number)).all())


# ============================================================
# Reaction CRUD
# ============================================================

def upsert_reaction(session: Session, reaction_data: dict, scheme_id: int) -> Reaction:
    """插入或更新 Reaction（按 scheme_id + cas_registry_id 去重）。"""
    cas = reaction_data.get("cas_registry_id")
    stmt = select(Reaction).where(
        Reaction.scheme_id == scheme_id,
        Reaction.cas_registry_id == cas
    )
    existing = session.exec(stmt).first()

    reaction_data["scheme_id"] = scheme_id

    if existing:
        for key, value in reaction_data.items():
            if hasattr(existing, key) and value is not None:
                setattr(existing, key, value)
        reaction = existing
    else:
        reaction = Reaction(**reaction_data)

    session.add(reaction)
    session.flush()
    return reaction


def get_reactions_for_scheme(session: Session, scheme_id: int) -> list[Reaction]:
    return list(session.exec(
        select(Reaction).where(Reaction.scheme_id == scheme_id)
    ).all())


# ============================================================
# ReactionCondition CRUD
# ============================================================

def add_condition(session: Session, condition_data: dict, reaction_id: int):
    """插入反应条件（按 reaction_id + 内容去重，避免补跑多轮重复累积）。"""
    stmt = select(ReactionCondition).where(
        ReactionCondition.reaction_id == reaction_id,
        ReactionCondition.step_number == condition_data.get("step_number"),
        ReactionCondition.reagents == condition_data.get("reagents"),
        ReactionCondition.catalysts == condition_data.get("catalysts"),
        ReactionCondition.solvents == condition_data.get("solvents"),
        ReactionCondition.temperature == condition_data.get("temperature"),
        ReactionCondition.time == condition_data.get("time"),
        ReactionCondition.other == condition_data.get("other"),
    )
    if session.exec(stmt).first():
        return  # 内容完全相同的条件已存在，跳过
    condition = ReactionCondition(reaction_id=reaction_id, **condition_data)
    session.add(condition)


# ============================================================
# ReactionEquation CRUD —— 合并 reactions + reaction_conditions
# ============================================================

def _condition_parts(conditions: list[ReactionCondition]) -> list[str]:
    """把去重后的条件列表组装成 [step] reagents (solvent; T; t) 形式的摘要片段。"""
    seen = set()
    parts = []
    for c in sorted(conditions, key=lambda x: x.step_number or ""):
        key = (c.step_number, c.reagents, c.catalysts, c.solvents,
               c.temperature, c.time, c.other)
        if key in seen:
            continue  # 补跑多轮可能重复累积，按内容去重
        seen.add(key)
        segs = []
        if c.reagents:
            segs.append(c.reagents)
        if c.catalysts:
            segs.append(f"catalysts: {c.catalysts}")
        if c.solvents:
            segs.append(c.solvents)
        if c.temperature:
            segs.append(c.temperature)
        if c.time:
            segs.append(c.time)
        if c.other:
            segs.append(c.other)
        if not segs:
            continue
        label = f"[{c.step_number}] " if c.step_number else ""
        parts.append(label + "; ".join(segs))
    return parts


def build_equation_text(reaction: Reaction, conditions: list[ReactionCondition]) -> dict:
    """组装完整化学反应式。

    返回 {"equation", "reactant_smiles", "product_smiles", "conditions_summary"}
    """
    reactant = (reaction.reactant_smiles or reaction.reactants_en
                or reaction.reactants_zh or reaction.reactants_text or "?")
    product = (reaction.product_smiles or reaction.products_en
               or reaction.products_zh or reaction.products_text or "?")
    # 中文版：中文名优先，缺失时回退 SMILES / 英文名
    reactant_zh = (reaction.reactants_zh or reaction.reactant_smiles
                   or reaction.reactants_en or "?")
    product_zh = (reaction.products_zh or reaction.product_smiles
                  or reaction.products_en or "?")
    parts = _condition_parts(conditions)
    cond_text = " | ".join(parts) if parts else None
    if cond_text:
        equation = f"{reactant} ({cond_text}) >> {product}"
        equation_zh = f"{reactant_zh} ({cond_text}) >> {product_zh}"
    else:
        equation = f"{reactant} >> {product}"
        equation_zh = f"{reactant_zh} >> {product_zh}"
    return {
        "equation": equation,
        "equation_zh": equation_zh,
        "reactant_smiles": reaction.reactant_smiles,
        "product_smiles": reaction.product_smiles,
        "conditions_summary": cond_text,
    }


def upsert_reaction_equation(session: Session, reaction: Reaction):
    """按 reaction_id upsert 化学反应式（合并 SMILES + 条件）。"""
    conditions = list(session.exec(
        select(ReactionCondition).where(ReactionCondition.reaction_id == reaction.id)
    ).all())
    data = build_equation_text(reaction, conditions)

    stmt = select(ReactionEquation).where(ReactionEquation.reaction_id == reaction.id)
    existing = session.exec(stmt).first()
    if existing:
        existing.equation = data["equation"]
        existing.equation_zh = data["equation_zh"]
        existing.reactant_smiles = data["reactant_smiles"]
        existing.product_smiles = data["product_smiles"]
        existing.conditions_summary = data["conditions_summary"]
        session.add(existing)
    else:
        session.add(ReactionEquation(reaction_id=reaction.id, **data))
    session.flush()


def rebuild_all_equations(session: Session) -> int:
    """全量重建所有 reaction 的化学反应式，返回条数。"""
    reactions = list(session.exec(select(Reaction)).all())
    for r in reactions:
        upsert_reaction_equation(session, r)
    return len(reactions)


# ============================================================
# Literature CRUD
# ============================================================

def upsert_literature(session: Session, lit_data: dict, reaction_id: int):
    """插入或更新文献（一个 reaction 只对应一篇文献）。"""
    stmt = select(Literature).where(Literature.reaction_id == reaction_id)
    existing = session.exec(stmt).first()

    if existing:
        for key, value in lit_data.items():
            if hasattr(existing, key) and value is not None:
                setattr(existing, key, value)
    else:
        session.add(Literature(reaction_id=reaction_id, **lit_data))


# ============================================================
# ExtractionLog CRUD
# ============================================================

def save_extraction_log(session: Session, log_data: dict) -> ExtractionLog:
    log = ExtractionLog(**log_data)
    session.add(log)
    session.flush()
    return log


def get_extraction_stats(session: Session) -> dict:
    """获取提取统计信息。"""
    total_schemes = session.exec(select(Scheme)).all()
    total_reactions = session.exec(select(Reaction)).all()
    logs = session.exec(select(ExtractionLog).order_by(ExtractionLog.batch_number)).all()

    return {
        "total_schemes": len(total_schemes),
        "total_reactions": len(total_reactions),
        "total_batches": len(logs),
        "successful_batches": sum(1 for l in logs if l.status == "success"),
        "failed_batches": sum(1 for l in logs if l.status == "failed"),
        "total_tokens": sum(l.tokens_used or 0 for l in logs),
        "total_duration_seconds": sum(l.duration_seconds or 0 for l in logs),
    }
