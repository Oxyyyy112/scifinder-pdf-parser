#!/usr/bin/env python3
"""
SciFinder 反应数据提取工具

从 SciFinder 导出的 PDF 中提取 Scheme → Reaction 层级数据，
通过多模态 LLM（Gemini 2.5 Pro / GPT-4o）识别化学结构图、
反应条件、产率和文献引用，结构化写入 SQLite 数据库。

用法:
    python main.py                  # 完整提取
    python main.py --dry-run        # 预览分批但不调用 API
    python main.py --resume 5       # 从第 5 批断点续传
    python main.py --report         # 仅查看已提取的统计

环境要求:
    cp .env.example .env   # 然后填入 API Key
    pip install -r requirements.txt
"""
import argparse
import sys

from config import config, apply_extraction_mode
from database import init_database, get_session, get_extraction_stats, rebuild_all_equations
from llm_client import create_llm_client
from extractor import Extractor
from pdf_processor import PDFProcessor


def cmd_dry_run():
    """预览分批策略，不实际调用 API。"""
    pdf = PDFProcessor(config.PDF_PATH, config.RENDER_DPI)
    print(f"📄 PDF: {config.PDF_PATH}")
    print(f"   总页数: {pdf.total_pages}")

    batches = pdf.create_batches(config.PAGES_PER_BATCH)
    print(f"\n📋 计划批次: {len(batches)}")
    print(f"   每批最多: {config.PAGES_PER_BATCH} 页")
    print(f"   渲染 DPI: {config.RENDER_DPI}")

    print(f"\n{'批次':>5} {'起始页':>6} {'结束页':>6} {'页数':>5}")
    print("-" * 30)
    for b in batches:
        n_pages = b["page_end"] - b["page_start"] + 1
        print(f"{b['batch_id']:>5} {b['page_start']:>6} {b['page_end']:>6} {n_pages:>5}")

    # 估算成本
    total_pages = sum(b["page_end"] - b["page_start"] + 1 for b in batches)
    # 粗略估计：200DPI 下每页约 0.5MB 图片 ≈ 300-500 token/页
    est_input_tokens = total_pages * 500 + len(batches) * 200  # 图片 + prompt
    est_output_tokens = len(batches) * 3000  # 每批约 3K 输出 token

    if config.LLM_PROVIDER == "gemini":
        input_cost = est_input_tokens / 1_000_000 * 1.25
        output_cost = est_output_tokens / 1_000_000 * 10.00
    else:
        input_cost = est_input_tokens / 1_000_000 * 2.50
        output_cost = est_output_tokens / 1_000_000 * 10.00

    print(f"\n💰 估算成本 ({config.LLM_PROVIDER}):")
    print(f"   输入 Token: ~{est_input_tokens:,}")
    print(f"   输出 Token: ~{est_output_tokens:,}")
    print(f"   预估费用: ${input_cost + output_cost:.2f}")

    pdf.close()


MODE_DESC = {
    "gemini_fullpage": "📖 整页视觉端到端：Gemini 直接读整页图片输出结构化数据（更准确、更贵、更慢）",
    "ocsr_deepseek": "🔬 OCSR 裁剪识别 + DeepSeek 文本解析（更快、更便宜，SMILES 完整度略低）",
}


def cmd_extract(resume_batch: int = 1, only_failed: bool = False, mode: str = None):
    """完整提取流程。

    Args:
        mode: 提取模式 gemini_fullpage / ocsr_deepseek（None 时用 .env 的 EXTRACTION_MODE）
    """
    if mode:
        try:
            apply_extraction_mode(mode)
        except ValueError as e:
            print(f"❌ {e}")
            sys.exit(1)

    errors = config.validate()
    if errors:
        print("❌ 配置错误:")
        for e in errors:
            print(f"   - {e}")
        sys.exit(1)

    print(MODE_DESC.get(config.EXTRACTION_MODE, ""))
    print()

    # 初始化
    engine = init_database(config.DATABASE_PATH)
    llm_client = create_llm_client()

    # 运行
    extractor = Extractor(
        pdf_path=config.PDF_PATH,
        llm_client=llm_client,
        engine=engine,
        render_dpi=config.RENDER_DPI,
        pages_per_batch=config.PAGES_PER_BATCH,
        api_call_interval=config.API_CALL_INTERVAL,
        max_retries=config.MAX_RETRIES,
    )

    stats = extractor.run(resume_batch=resume_batch, only_failed=only_failed)
    return stats


def cmd_rebuild_equations():
    """全量重建化学反应式（reactions + reaction_conditions → reaction_equations）。"""
    engine = init_database(config.DATABASE_PATH)
    session = get_session(engine)
    n = rebuild_all_equations(session)
    session.commit()
    session.close()
    print(f"✅ 化学反应式重建完成: {n} 条")


def cmd_report():
    """查看已提取的统计信息。"""
    engine = init_database(config.DATABASE_PATH)
    session = get_session(engine)
    stats = get_extraction_stats(session)

    print("📊 提取统计:")
    print(f"   Scheme 总数: {stats['total_schemes']}")
    print(f"   Reaction 总数: {stats['total_reactions']}")
    print(f"   处理批次: {stats['total_batches']}")
    print(f"   成功批次: {stats['successful_batches']}")
    print(f"   失败批次: {stats['failed_batches']}")
    print(f"   总 Token: {stats['total_tokens']:,}")
    print(f"   总耗时: {stats['total_duration_seconds']:.0f}s")

    # 列出前 5 个 Scheme
    from models import Scheme
    schemes = session.exec(
        "SELECT scheme_number, reaction_count, overall_yield, page_start "
        "FROM schemes ORDER BY scheme_number LIMIT 10"
    ).all()
    if schemes:
        print(f"\n   前 10 个 Scheme:")
        for s in schemes:
            print(f"     Scheme {s[0]}: {s[1]} reactions, yield={s[2]}, page={s[3]}")

    session.close()


def main():
    parser = argparse.ArgumentParser(
        description="SciFinder 反应数据提取工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python main.py                 # 完整提取
  python main.py --dry-run       # 预览分批计划
  python main.py --resume 5      # 断点续传
  python main.py --report        # 查看统计
        """,
    )
    parser.add_argument("--dry-run", action="store_true", help="预览分批策略，不调用 API")
    parser.add_argument("--mode", choices=["gemini_fullpage", "ocsr_deepseek"], default=None,
                        help="提取模式（覆盖 .env 的 EXTRACTION_MODE）：gemini_fullpage 整页端到端 / ocsr_deepseek OCSR+DeepSeek")
    parser.add_argument("--resume", type=int, default=1, help="从指定批次断点续传（1-based）")
    parser.add_argument("--resume-failed", action="store_true", help="补跑模式：只重跑最近一次运行失败的批次")
    parser.add_argument("--rebuild-equations", action="store_true", help="全量重建化学反应式表（reaction_equations）")
    parser.add_argument("--report", action="store_true", help="仅查看已提取的统计信息")
    args = parser.parse_args()

    if args.report:
        cmd_report()
    elif args.dry_run:
        cmd_dry_run()
    elif args.rebuild_equations:
        cmd_rebuild_equations()
    else:
        cmd_extract(resume_batch=args.resume, only_failed=args.resume_failed, mode=args.mode)


if __name__ == "__main__":
    main()
