# SciFinder 反应数据提取工具

从 SciFinder 导出的 PDF 中，通过多模态 LLM 识别化学结构图和文本，提取 Scheme → Reaction 层级数据，结构化写入 SQLite 数据库。

## 快速开始

```bash
# 1. 安装依赖
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# 2. 配置 API Key
cp .env.example .env
# 编辑 .env，设置 LLM_PROVIDER=deepseek/gemini/openai，填入对应的 KEY

# 3. 预览分批计划（不消耗 API）
python main.py --dry-run

# 4. 运行单元测试（不需要 API Key）
python test_extraction.py --unit

# 5. 完整提取
python main.py

# 6. 查看统计
python main.py --report
```

## 项目结构

```
chetrans/
├── main.py              # CLI 入口（dry-run / extract / resume / report）
├── config.py            # .env 配置管理
├── models.py            # SQLAlchemy ORM + Pydantic 校验模型
├── database.py          # SQLite 初始化与 CRUD
├── pdf_processor.py     # PDF 预处理（渲染、分页、Scheme 检测）
├── llm_client.py        # LLM API 客户端（Gemini / GPT-4o）
├── extractor.py         # 提取编排器（PDF → LLM → DB）
├── test_extraction.py   # 测试方案
├── requirements.txt     # Python 依赖
├── .env.example         # 环境变量模板
└── document/            # 输入 PDF 目录
    └── 1.pdf            # SciFinder 导出的 PDF
```

## 架构设计

### 数据流

```
PDF (91页, 447 reactions)
  │
  ├─► PDFProcessor ──► 文本提取 ──► Scheme 边界检测
  │                   ──► 页面渲染为 PNG (base64)
  │
  ├─► LLMClient ──► 多模态模型识别结构图 + 文本
  │                ──► 返回 JSON (schemes → reactions → conditions/literature)
  │
  ├─► Extractor ──► Pydantic 校验
  │               ──► 交叉校验 (文本参考数据 vs LLM 输出)
  │
  └─► Database ──► SQLite (schemes / reactions / conditions / literature / logs)
```

### 数据库 Schema (SQLite + SQLAlchemy/SQLModel)

| 表名 | 说明 | 关键字段 |
|------|------|----------|
| `schemes` | Scheme 级信息 | scheme_number, reaction_count, overall_yield, page_start/end, raw_json |
| `reactions` | 反应实例 | cas_registry_id, yield_, steps, reactants_text, products_text, page, raw_json |
| `reaction_conditions` | 反应条件 | step_number, reagents, catalysts, solvents, temperature, time |
| `literature` | 文献引用 | title, authors, journal, year, volume, pages |
| `extraction_log` | 提取日志 | batch_number, status, schemes_found, tokens_used, duration |

所有表均保留 `raw_json` 字段方便回溯原始 LLM 输出。

### LLM JSON Schema（发送给模型的提取格式）

```json
{
  "schemes": [{
    "scheme_number": 1,
    "reaction_count": 1,
    "overall_yield": "100%",
    "overall_steps": "1",
    "description": "...",
    "page_start": 2,
    "page_end": 2,
    "reactions": [{
      "cas_registry_id": "31-614-CAS-26108037",
      "yield": "100%",
      "steps": 1,
      "reactants": ["benzaldehyde"],
      "products": ["cinnamic acid"],
      "conditions": [{
        "step_number": "1.1",
        "reagents": ["piperidine"],
        "catalysts": [],
        "solvents": ["pyridine"],
        "temperature": "reflux",
        "time": "6 h",
        "other": null
      }],
      "literature": {
        "title": "...",
        "authors": "...",
        "journal": "Tetrahedron",
        "year": 2004,
        "volume": "60(39)",
        "pages": "8711-8720",
        "doi": null
      },
      "page": 2,
      "notes": null
    }]
  }],
  "warnings": []
}
```

## 模型推荐

| 模型 | 推荐度 | 理由 | 预估费用 (91页) |
|------|--------|------|----------------|
| **DeepSeek Chat** | ⭐⭐⭐ 当前使用 | 兼容 OpenAI SDK、视觉理解、成本极低、中文友好 | ~$0.10 |
| **Gemini 2.5 Pro** | ⭐⭐⭐ 首选 | 原生多模态、化学结构图识别好、1M token 上下文 | ~$0.66 |
| GPT-4o | ⭐⭐ 备选 | 结构化输出稳定、JSON mode 好、但成本高 | ~$0.72 |

**配置方式**：编辑 `.env` 中的 `LLM_PROVIDER=deepseek` / `gemini` / `openai`。

## 分页/分批策略

- **总页数**：91 页
- **每批页数**：5 页（可在 .env 中调整 `PAGES_PER_BATCH`）
- **总批次数**：20 批
- **重叠策略**：每批渲染时附带前后各 1 页上下文（帮助模型理解跨页内容）
- **Scheme 对齐**：批次边界尽量对齐 Scheme 起始页，避免同一 Scheme 被切到两批
- **断点续传**：`python main.py --resume 5` 从第 5 批继续

## 重试与校验机制

### 三层保障

1. **API 调用重试**：指数退避（1s → 2s → 4s），最多 3 次
2. **JSON 修复**：自动处理 markdown 代码块、尾随逗号、注释等问题
3. **Pydantic 校验**：每个 Scheme/Reaction 对象进行类型校验，记录违规

### 防误识别策略

- Prompt 明确规定：**只提取页面上可见的数据，不假设/补全信息**
- 通过 PDF 文本层预提取 CAS 号作为 LLM 结果的交叉参考
- Reaction 必须有可见的 CAS Registry ID 才算有效
- 不做纯文本模糊匹配、不把期刊名/标题误认为反应

## 测试方案

### 测试层级

| 测试 | 命令 | 需要 API Key | 说明 |
|------|------|-------------|------|
| 单元测试 | `python test_extraction.py --unit` | ❌ | PDF 渲染、JSON 解析、数据模型、数据库 CRUD |
| 参考数据检查 | `python test_extraction.py --ref-check` | ❌ | 验证 PDF 文本提取的 CAS/Scheme/文献统计 |
| Smoke Test | `python test_extraction.py --smoke` | ✅ | 真实 LLM 调用，提取 2 页验证端到端流程 |
| 完整测试 | `python test_extraction.py --all` | ❌ | 单元 + 参考数据检查 |

### 测试覆盖

- ✅ PDF 页面渲染（PyMuPDF，150/200/300 DPI）
- ✅ Scheme 边界检测（114 个 Scheme 全部检测到）
- ✅ 批次划分（20 批，91 页，无异常批次）
- ✅ JSON 解析与修复（markdown 包裹、尾随逗号、注释）
- ✅ Pydantic 校验（SchemePD、ReactionPD、ConditionPD、LiteraturePD）
- ✅ 数据库 CRUD（临时 SQLite，upsert 去重逻辑）
- ✅ 文本参考数据统计（394 CAS IDs，114 Schemes，~400+ 文献）
- ✅ 成本估算（Gemini ~$0.66，OpenAI ~$0.72）

## 断点续传

如果提取过程因网络/API 限速中断：

```bash
# 查看已完成的批次
python main.py --report

# 从第 N 批继续
python main.py --resume 12

# 或在 .env 中设置
RESUME_BATCH=12
```

数据库使用 upsert 逻辑（按 scheme_number / cas_registry_id 去重），重复运行不会产生重复数据。

## .env 配置说明

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `LLM_PROVIDER` | `gemini` | 模型提供商：`gemini` 或 `openai` |
| `GEMINI_API_KEY` | (必填) | [Google AI Studio](https://aistudio.google.com/apikey) 获取 |
| `GEMINI_MODEL` | `gemini-2.5-pro` | Gemini 模型名 |
| `OPENAI_API_KEY` | (必填) | [OpenAI Platform](https://platform.openai.com/api-keys) 获取 |
| `OPENAI_MODEL` | `gpt-4o` | OpenAI 模型名 |
| `PDF_PATH` | `document/1.pdf` | 输入 PDF 路径 |
| `DATABASE_PATH` | `data/reactions.db` | SQLite 数据库路径 |
| `PAGES_PER_BATCH` | `5` | 每批处理页数（含结构图的页建议 3-5） |
| `RENDER_DPI` | `200` | 页面渲染分辨率（150-200 推荐） |
| `API_CALL_INTERVAL` | `2.0` | API 调用间隔（秒） |
| `MAX_RETRIES` | `3` | 最大重试次数 |
| `RESUME_BATCH` | `1` | 断点续传起始批次 |

## 已知限制与注意事项

1. **结构图识别精度**：化学结构图通过多模态模型识别为文本描述（如 "benzaldehyde", "cinnamic acid"），精度取决于模型能力。Gemini 2.5 Pro 在有机化学结构识别方面表现较好但非 100% 准确。
2. **PDF 格式依赖**：代码依赖 SciFinder 导出 PDF 的固定格式（Scheme 声明、CAS 登记号格式）。如果 SciFinder 改变了导出格式，正则匹配可能需要调整。
3. **API 成本**：91 页完整提取约 $0.66-$0.72（Gemini），建议先用 `--dry-run` 和 `--smoke` 测试。
4. **数据隐私**：所有处理在本地进行，PDF 和数据库不离开用户环境。API 调用仅发送渲染后的页面图片。

## License

本工具仅供用户本地处理自有 SciFinder 数据使用。SciFinder 内容版权归 American Chemical Society (ACS) 所有。
