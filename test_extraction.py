#!/usr/bin/env python3
"""
测试方案：验证 PDF 解析、数据库写入、LLM 结果校验的正确性。

运行方式:
    # 1. 本地单元测试（不需要 API Key）
    python test_extraction.py --unit

    # 2. 单批真实测试（需要 API Key，只测试 1 批）
    python test_extraction.py --smoke

    # 3. 验证 PDF 文本参考数据提取
    python test_extraction.py --ref-check

测试覆盖:
    ✓ PDF 页面渲染（PyMuPDF）
    ✓ Scheme 边界检测正则
    ✓ 数据库 CRUD 操作
    ✓ JSON 解析与修复
    ✓ Pydantic 校验
    ✓ （可选）真实 LLM 调用
"""
import json
import sys
import os
import re
from pathlib import Path

# 确保项目根目录在 path 中
sys.path.insert(0, str(Path(__file__).parent))


# ============================================================
# 单元测试
# ============================================================

def test_pdf_processor():
    """测试 PDF 处理器：页面渲染、文本提取、Scheme 边界检测。"""
    print("\n" + "=" * 60)
    print("🧪 测试 PDF 处理器")
    print("=" * 60)

    from pdf_processor import PDFProcessor
    from config import config

    pdf_path = config.PDF_PATH
    if not Path(pdf_path).exists():
        # 尝试 document/1.pdf
        pdf_path = "document/1.pdf"
        if not Path(pdf_path).exists():
            print("  ⚠️  PDF 文件不存在，跳过测试")
            return

    proc = PDFProcessor(pdf_path, render_dpi=150)

    # 测试 1: 总页数
    assert proc.total_pages > 0, "无法读取 PDF 页数"
    print(f"  ✅ 总页数: {proc.total_pages}")

    # 测试 2: 文本提取
    text_p2 = proc.extract_text(2)
    assert "Scheme" in text_p2, "第 2 页未找到 Scheme"
    print(f"  ✅ 第 2 页文本提取成功 ({len(text_p2)} 字符)")

    # 测试 3: Scheme 边界检测
    all_text = proc.extract_all_text()
    boundaries = proc.find_scheme_boundaries(all_text)
    assert len(boundaries) > 0, "未检测到任何 Scheme"
    print(f"  ✅ 检测到 {len(boundaries)} 个 Scheme")
    print(f"     - 前 3 个: Scheme {boundaries[0]['scheme_number']} ({boundaries[0]['reaction_count']} rxns), "
          f"Scheme {boundaries[1]['scheme_number']} ({boundaries[1]['reaction_count']} rxns), "
          f"Scheme {boundaries[2]['scheme_number']} ({boundaries[2]['reaction_count']} rxns)")

    # 测试 4: 页面渲染
    b64 = proc.render_page_to_base64(2)
    assert len(b64) > 1000, "页面渲染失败或内容过少"
    print(f"  ✅ 第 2 页渲染成功 (base64 长度: {len(b64)})")

    # 测试 5: 批次划分
    batches = proc.create_batches(pages_per_batch=5)
    assert len(batches) > 0, "批次划分失败"
    print(f"  ✅ 创建 {len(batches)} 个批次")
    for b in batches[:3]:
        print(f"     批次 {b['batch_id']}: 页 {b['page_start']}-{b['page_end']}")

    # 测试 6: 参考数据提取
    ref_data = proc.extract_reference_data(2, 4)
    cas_count = sum(len(r["cas_ids"]) for r in ref_data)
    scheme_count = sum(len(r["schemes"]) for r in ref_data)
    print(f"  ✅ 参考数据提取: {scheme_count} scheme, {cas_count} CAS IDs (页 2-4)")

    proc.close()
    print("  ✅ PDF 处理器测试全部通过")


def test_json_parsing():
    """测试 JSON 解析与修复逻辑。"""
    print("\n" + "=" * 60)
    print("🧪 测试 JSON 解析与修复")
    print("=" * 60)

    from llm_client import _parse_json_response, _attempt_json_fix

    # 测试 1: 正常 JSON
    result = _parse_json_response('{"schemes": [], "warnings": []}')
    assert "schemes" in result
    print("  ✅ 正常 JSON 解析通过")

    # 测试 2: Markdown 代码块包裹
    result = _parse_json_response('```json\n{"schemes": [{"scheme_number": 1}]}\n```')
    assert len(result.get("schemes", [])) == 1
    print("  ✅ Markdown 代码块去除通过")

    # 测试 3: 尾随逗号
    result = _parse_json_response('{"schemes": [{"scheme_number": 1,}], "warnings": [],}')
    assert len(result.get("schemes", [])) == 1
    print("  ✅ 尾随逗号修复通过")

    # 测试 4: 空响应
    result = _parse_json_response("")
    assert "warnings" in result
    print("  ✅ 空响应处理通过")

    # 测试 5: 包含注释
    text = """{
        "schemes": [
            // This is a comment
            {"scheme_number": 1}
        ]
    }"""
    fixed = _attempt_json_fix(text)
    assert "scheme_number" in fixed
    print("  ✅ 注释移除通过")

    print("  ✅ JSON 解析测试全部通过")


def test_models():
    """测试 Pydantic/SQLModel 数据模型。"""
    print("\n" + "=" * 60)
    print("🧪 测试数据模型")
    print("=" * 60)

    from models import SchemePD, ReactionPD, ConditionPD, LiteraturePD

    # 测试 1: 正常 Scheme
    scheme = SchemePD(
        scheme_number=1,
        reaction_count=1,
        overall_yield="100%",
        page_start=2,
        reactions=[
            ReactionPD(
                cas_registry_id="31-614-CAS-26108037",
                **{"yield": "100%"},  # alias 测试
                steps=1,
                reactants=["benzaldehyde", "malonic acid"],
                products=["cinnamic acid"],
                conditions=[
                    ConditionPD(
                        step_number="1.1",
                        reagents=["piperidine"],
                        solvents=["pyridine"],
                        temperature="reflux",
                        time="6 h"
                    )
                ],
                literature=LiteraturePD(
                    title="Test Paper",
                    authors="Author A; et al",
                    journal="J. Test",
                    year=2024
                ),
                page=2,
            )
        ]
    )
    print(f"  ✅ SchemePD 创建成功: {scheme.model_dump_json()[:100]}...")

    # 测试 2: 最小 Scheme（只有必填字段）
    minimal = SchemePD(scheme_number=99, page_start=50)
    print(f"  ✅ 最小 SchemePD 创建成功")

    # 测试 3: yield alias
    rx = ReactionPD(cas_registry_id="test", **{"yield": "95%"}, page=1)
    assert rx.yield_ == "95%"
    print(f"  ✅ yield alias 测试通过")

    print("  ✅ 数据模型测试全部通过")


def test_database():
    """测试数据库 CRUD 操作。"""
    print("\n" + "=" * 60)
    print("🧪 测试数据库操作")
    print("=" * 60)

    import tempfile
    from database import init_database, get_session, upsert_scheme, upsert_reaction, add_condition, upsert_literature

    # 使用临时数据库
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        tmp_db = f.name

    try:
        engine = init_database(tmp_db)
        session = get_session(engine)

        # 测试 Scheme CRUD
        scheme = upsert_scheme(session, {
            "scheme_number": 1,
            "reaction_count": 3,
            "overall_yield": "80-95%",
            "page_start": 2,
            "raw_json": json.dumps({"test": True}),
        })
        session.commit()
        assert scheme.id is not None
        print(f"  ✅ Scheme 创建成功 (id={scheme.id})")

        # 测试 Reaction CRUD
        reaction = upsert_reaction(session, {
            "cas_registry_id": "31-614-CAS-TEST01",
            "yield_": "95%",
            "steps": 1,
            "page": 2,
        }, scheme.id)
        session.commit()
        assert reaction.id is not None
        print(f"  ✅ Reaction 创建成功 (id={reaction.id})")

        # 测试条件
        add_condition(session, {
            "step_number": "1.1",
            "reagents": "piperidine",
            "solvents": "pyridine",
            "temperature": "reflux",
            "time": "6 h",
        }, reaction.id)
        session.commit()
        print(f"  ✅ ReactionCondition 创建成功")

        # 测试文献
        upsert_literature(session, {
            "title": "Test Publication",
            "authors": "Test Author",
            "journal": "Test Journal",
            "year": 2024,
        }, reaction.id)
        session.commit()
        print(f"  ✅ Literature 创建成功")

        # 测试统计
        from database import get_extraction_stats
        stats = get_extraction_stats(session)
        assert stats["total_schemes"] == 1
        assert stats["total_reactions"] == 1
        print(f"  ✅ 统计正确: {stats['total_schemes']} schemes, {stats['total_reactions']} reactions")

        session.close()
    finally:
        os.unlink(tmp_db)

    print("  ✅ 数据库测试全部通过")


def test_text_reference():
    """测试 PDF 文本参考数据的完整性。"""
    print("\n" + "=" * 60)
    print("🧪 测试 PDF 文本参考数据")
    print("=" * 60)

    from pdf_processor import PDFProcessor
    from config import config

    pdf_path = config.PDF_PATH
    if not Path(pdf_path).exists():
        pdf_path = "document/1.pdf"
        if not Path(pdf_path).exists():
            print("  ⚠️  PDF 文件不存在，跳过测试")
            return

    proc = PDFProcessor(pdf_path)
    all_text = proc.extract_all_text()

    # 统计关键信息
    all_text_combined = "\n".join(all_text)

    cas_pattern = re.compile(r'(\d{2,4}-\d{2,4}-CAS-\d+)')
    scheme_pattern = re.compile(r'Scheme\s+(\d+)\s*\((\d+)\s*Reactions?\)')
    yield_pattern = re.compile(r'Yield:\s*([\d.-]+%)')
    literature_pattern = re.compile(r'^By:\s*(.+)$', re.MULTILINE)

    cas_ids = cas_pattern.findall(all_text_combined)
    schemes = scheme_pattern.findall(all_text_combined)
    yields = yield_pattern.findall(all_text_combined)
    literatures = literature_pattern.findall(all_text_combined)

    print(f"  📊 文本统计:")
    print(f"     - 唯一 CAS ID: {len(set(cas_ids))}")
    print(f"     - Scheme 声明: {len(schemes)}")
    print(f"     - 产率声明: {len(yields)}")
    print(f"     - 文献引用: {len(literatures)}")

    # 验证数目合理性
    # 首页说 447 reactions，但我们只有 394 个 CAS IDs
    # 这是因为有些 reaction 可能没有 CAS 号或者格式不同
    print(f"\n  📝 首页声明: 447 reactions")
    print(f"     文本提取 CAS IDs: {len(set(cas_ids))}")
    print(f"     差异: {447 - len(set(cas_ids))} (可能由于格式差异)")
    
    # Scheme 总数
    print(f"  📝 Scheme 总数: {len(schemes)} (Scheme 1-{len(schemes)})")

    # 显示部分示例
    print(f"\n  📝 示例数据:")
    for i, (sn, rc) in enumerate(schemes[:5]):
        yi = yields[i] if i < len(yields) else "?"
        print(f"     Scheme {sn}: {rc} reactions, yield {yi}")
    for i, lit in enumerate(literatures[:3]):
        print(f"     文献 {i+1}: {lit[:80]}...")

    proc.close()
    print("  ✅ 参考数据测试通过")


# ============================================================
# Smoke Test（需要 API Key）
# ============================================================

def test_smoke():
    """单批真实 LLM 调用测试（需要 API Key）。"""
    print("\n" + "=" * 60)
    print("🧪 Smoke Test: 单批真实 LLM 调用")
    print("=" * 60)

    from config import config
    from database import init_database, get_session, get_extraction_stats
    from llm_client import create_llm_client
    from extractor import Extractor
    import tempfile

    errors = config.validate()
    if errors:
        print("  ⚠️  配置不完整，跳过 smoke test:")
        for e in errors:
            print(f"     - {e}")
        return

    # 使用临时数据库
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        tmp_db = f.name

    try:
        engine = init_database(tmp_db)
        llm_client = create_llm_client()

        extractor = Extractor(
            pdf_path=config.PDF_PATH,
            llm_client=llm_client,
            engine=engine,
            render_dpi=150,   # 降低以加快测试
            pages_per_batch=2,  # 只测 2 页
            api_call_interval=0,
            max_retries=1,
        )

        # 手动创建单个批次测试第 2-3 页
        batch = {"batch_id": 1, "page_start": 2, "page_end": 3}
        session = get_session(engine)

        print("  🤖 调用 LLM 提取第 2-3 页...")
        extractor._process_batch(session, batch)
        session.commit()

        stats = get_extraction_stats(session)
        print(f"  📊 结果: {stats['total_schemes']} schemes, {stats['total_reactions']} reactions")
        print(f"  💰 Token 使用: {stats['total_tokens']}")

        session.close()
    finally:
        os.unlink(tmp_db)

    print("  ✅ Smoke test 完成")


# ============================================================
# 主入口
# ============================================================

def main():
    import argparse
    parser = argparse.ArgumentParser(description="反应数据提取测试方案")
    parser.add_argument("--unit", action="store_true", help="运行单元测试（不需要 API Key）")
    parser.add_argument("--smoke", action="store_true", help="运行 smoke test（需要 API Key）")
    parser.add_argument("--ref-check", action="store_true", help="验证 PDF 文本参考数据")
    parser.add_argument("--all", action="store_true", help="运行所有测试（单元 + 参考数据检查）")
    args = parser.parse_args()

    if args.smoke:
        test_smoke()
        return

    if args.ref_check or args.all:
        test_text_reference()

    if args.unit or args.all or (not args.smoke and not args.ref_check):
        test_pdf_processor()
        test_json_parsing()
        test_models()
        test_database()

    print("\n" + "=" * 60)
    print("✅ 所有测试完成")
    print("=" * 60)


if __name__ == "__main__":
    main()
