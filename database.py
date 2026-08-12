"""
数据库初始化与 CRUD 操作。
使用 SQLite + SQLModel（SQLAlchemy ORM）。
"""
import json
from pathlib import Path
from datetime import datetime
from sqlmodel import SQLModel, Session, create_engine, select
from models import Scheme, Reaction, ReactionCondition, Literature, ExtractionLog


def init_database(db_path: str) -> Session:
    """初始化数据库，创建所有表，返回 Session 工厂。"""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{db_path}", echo=False)

    # 启用 WAL 模式提升并发性能
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(engine)
    return engine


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
    condition = ReactionCondition(reaction_id=reaction_id, **condition_data)
    session.add(condition)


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
