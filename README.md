# SciFinder 反应数据提取工具

从 SciFinder 导出的 PDF 中自动提取化学反应的**结构化数据**：

- 🔬 **OCSR 结构识别** — DECIMER 深度学习模型识别化学结构图，输出 SMILES
- 📄 **布局分析** — PyMuPDF 精确定位 Scheme 标题、结构图区域、反应条件
- 🤖 **LLM 字段解析** — DeepSeek / Gemini / GPT-4o 提取 CAS 号、产率、文献
- 🗄️ **SQLite 入库** — Scheme → Reaction → Conditions → Literature 四层结构化存储

> 实测 91 页 SciFinder PDF：113 个 Scheme、231 条 Reaction、157 个 SMILES 识别，**8 分钟**完成。

## 快速开始

```bash
# 1. 安装依赖
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# 2. 配置 API Key
cp .env.example .env
# 编辑 .env，填入 DEEPSEEK_API_KEY（或其他 provider 的 key）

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
├── main.py               # CLI 入口（dry-run / extract / resume / report）
├── config.py             # .env 配置管理（支持 deepseek / gemini / openai）
├── models.py             # SQLAlchemy ORM + Pydantic 校验（含 SMILES 字段）
├── database.py           # SQLite 初始化 + upsert CRUD
├── pdf_processor.py      # PDF 预处理（渲染、Scheme 检测、智能分批）
├── structure_cropper.py  # 结构图裁剪（文本块布局分析 → 定位裁剪区域）
├── ocsr_engine.py        # OCSR 引擎（DECIMER 本地识别 + Gemini Vision fallback）
├── llm_client.py         # LLM 客户端（DeepSeek / Gemini / GPT-4o）
├── extractor.py          # 提取编排器（裁剪→OCSR→LLM→校验→DB）
├── test_extraction.py    # 测试方案
├── requirements.txt      # Python 依赖
├── .env.example          # 环境变量模板
└── document/             # 输入 PDF 目录
```

## 架构设计

### 数据流

```
                     SciFinder PDF (由 wkhtmltopdf 生成)
                                │
          ┌─────────────────────┼─────────────────────┐
          ▼                     ▼                     ▼
   ┌──────────────┐    ┌────────────────┐    ┌──────────────┐
   │ ① 布局分析    │    │ ② 结构图裁剪    │    │ ③ 文本提取    │
   │ PyMuPDF      │    │ StructureCropper│    │ PyMuPDF      │
   │ 文本块 + 坐标  │    │ Scheme 下方区域  │    │ 逐页文本      │
   └──────────────┘    └───────┬────────┘    └──────┬───────┘
                               │                    │
                               ▼                    │
                      ┌────────────────┐            │
                      │ ④ OCSR 识别     │            │
                      │ DECIMER (本地)  │            │
                      │ PNG → SMILES   │            │
                      └───────┬────────┘            │
                              │                     │
                              └──────────┬──────────┘
                                         ▼
                                ┌────────────────┐
                                │ ⑤ LLM 字段解析  │
                                │ DeepSeek Chat  │
                                │ 文本+SMILES→JSON│
                                └───────┬────────┘
                                        ▼
                                ┌────────────────┐
                                │ ⑥ SQLite 入库   │
                                │ 5 张表 + raw_json│
                                └────────────────┘
```

### 核心技术选型

| 层 | 工具 | 说明 |
|----|------|------|
| PDF 解析 | **PyMuPDF** | 精确文本坐标、高 DPI 渲染、矢量图形支持 |
| 结构图定位 | **文本块布局分析** | 检测 Scheme 标题下方左栏空白区域 |
| OCSR 识别 | **DECIMER v2** | 深度学习模型，PNG→SMILES，本地运行 |
| OCSR 兜底 | **Gemini 2.5 Pro** | DECIMER 失败时自动 fallback（需 API Key） |
| 文本提取 | **DeepSeek Chat** | 成本 ~$0.10/91页，中文友好，兼容 OpenAI SDK |
| 数据库 | **SQLite + SQLAlchemy** | 5 表、upsert 去重、WAL 模式 |

### 数据库 Schema

| 表名 | 关键字段 |
|------|----------|
| `schemes` | scheme_number, reaction_count, overall_yield, page_start/end, raw_json |
| `reactions` | cas_registry_id, yield_, steps, **reactant_smiles**, **product_smiles**, ocsr_method, ocsr_confidence, page, raw_json |
| `reaction_conditions` | step_number, reagents, catalysts, solvents, temperature, time |
| `literature` | title, authors, journal, year, volume, pages |
| `extraction_log` | batch_number, status, schemes_found, tokens_used, duration |

## 模型推荐

| 模型 | 角色 | 费用 (91页) | 说明 |
|------|------|-------------|------|
| **DeepSeek Chat** | 文本字段解析 | ~$0.10 | 默认使用，纯文本模式，中文友好 |
| **DECIMER v2** | OCSR 结构识别 | 免费 | 本地运行，需下载 285MB 模型（一次） |
| **Gemini 2.5 Pro** | OCSR fallback | ~$0.66 | DECIMER 失败时自动启用 |
| GPT-4o | 备选 | ~$0.72 | 结构化输出能力强 |

## 分页/分批策略

- 每批 5 页（`.env` 中 `PAGES_PER_BATCH` 可调）
- 批次边界自动对齐 Scheme 起始页
- 前后各 1 页上下文重叠
- 支持断点续传：`python main.py --resume 5`

## 重试与校验

1. **API 重试** — 指数退避（1s/2s/4s），最多 3 次
2. **JSON 修复** — markdown 代码块剥离、尾随逗号、注释清理
3. **Pydantic 校验** — Scheme/Reaction/Condition/Literature 分层验证
4. **防误识别** — CAS Registry ID 必须可见、不假设不补全、不把期刊名当反应

## 测试方案

| 测试 | 命令 | API Key |
|------|------|:--:|
| 单元测试（PDF/JSON/DB/模型） | `python test_extraction.py --unit` | ❌ |
| 参考数据检查 | `python test_extraction.py --ref-check` | ❌ |
| Smoke test（2 页真实 LLM） | `python test_extraction.py --smoke` | ✅ |

## .env 配置

| 变量 | 默认 | 说明 |
|------|------|------|
| `LLM_PROVIDER` | `deepseek` | `deepseek` / `gemini` / `openai` |
| `DEEPSEEK_API_KEY` | (必填) | DeepSeek Platform 获取 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | 模型名 |
| `GEMINI_API_KEY` | (可选) | 用于 OCSR fallback |
| `OPENAI_API_KEY` | (可选) | 备选 LLM |
| `PAGES_PER_BATCH` | `5` | 每批页数 |
| `RENDER_DPI` | `200` | 页面渲染分辨率 |
| `MAX_RETRIES` | `3` | API 调用重试次数 |
| `RESUME_BATCH` | `1` | 断点续传起始批次 |

## License

MIT — 仅供本地处理自有 SciFinder 数据使用。SciFinder 内容版权归 American Chemical Society (ACS) 所有。
