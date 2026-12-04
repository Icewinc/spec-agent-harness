# 04 - v1.0 规范：智能开关电源与 ESP32 固件研发诊断与发版门禁平台（Platform Layer）

> 本文档是 `spec-agent-harness` **v1.0（Slice 13–17）** 的正式 SDD 规范（已合入执行侧开工前审校的 P0 1–9 与 P1 1–15 全部定夺）。在 `v0.4.1` 确定性内核（Core 层）稳定封板的基础上，同仓增量建设 **Platform 服务层（`services/rd_gate/`）**，提供可持久化运行、可 Docker Compose 一键上线的研发诊断与发版门禁服务。
>
> **核心边界**：
> - 严禁破坏 Core 层（`src/spec_agent_harness/`）的零数据库、零 Web 框架纯度（Slice 13 起增加机械单测扫描 `src/spec_agent_harness/` 零导入 `services`）；
> - 严禁 `services` 直接 `import examples`（Platform 独立在 `services/rd_gate/domain/` 实现规则，并以版本化种子为唯一数据源，通过一致性单测校验与 `examples/stm32-smps-dvt/` 数值对齐）；
> - 所有 Platform 专属依赖放入 `pyproject.toml` 的 `[project.optional-dependencies] platform` 可选组；
> - `03` 文档中留待 v0.5 的增强项（`harness freeze`、`no_public_signature_change` 机械门禁）继续独立延后，不混入 v1.0 主线。

---

## 1. 业务定位与核心闭环

- **目标场景**：电子与嵌入式硬件研发中心（R&D Lab）——聚焦同一块智能电源/物联网控制板卡的“硬件 + 固件”两端：
  1. **开关电源 DVT 研发测试与规格书/勘误合规核查**：独立实现并与 `examples/stm32-smps-dvt/` 数值对齐的 10 项 DVT 规则，结合官方电源芯片 Datasheet / Errata 与结构化 BOM（CSV/JSON），检出硬红线越界与版本不匹配问题。
  2. **ESP32 固件联调崩溃诊断与发版门禁**：解析 ESP32（ESP-IDF v4.x / v5.x 常见格式）串口 Panic 崩溃回溯日志，结合版本隔离的官方 Errata 与发版硬规则，输出带页码溯源的归因报告与放行/拦截决策（明确不承诺 ELF 地址符号化）。
- **工程底线（4 条不可妥协）**：
  1. **自洽**：避开微秒级硬件实时闭环控制与图像波形端到端识别，所有波形/BOM 输入均采用结构化数值或标准 CSV/文本日志。
  2. **持久化运行**：任务与每一步状态变迁均不可变落库 PostgreSQL 16，采用 **FastAPI 单 worker + 启动扫描未终态 Job 恢复 + PG 行级锁（`FOR UPDATE SKIP LOCKED`）** 保障断点续跑与防重入。
  3. **可上线**：提供 `Docker Compose`（`PostgreSQL 16 + pgvector` + `FastAPI`），服务默认绑定 `127.0.0.1`（公网部署需配置 `RD_GATE_API_KEY` 与 CORS 白名单），支持 `/healthz` 健康检查与环境变量切换离线/真实模型模式。
  4. **契合业务痛点**：解决“研发文档跨版本污染、串口崩溃排查慢、发版缺确定性红线兜底”三大高频痛点。

---

## 2. 数据底座与持久化 Schema（PostgreSQL 16 + `pgvector`）

采用单一 PostgreSQL 16 + `pgvector` 底座、**手写幂等 SQL 迁移 + `schema_migrations` 表**（不引入 Alembic，首行执行 `CREATE EXTENSION IF NOT EXISTS vector`），收敛为 **6 张紧实核心表**：

1. **`controlled_docs`**（受控工程文档主表）：
   - `doc_id` (PK)、`target_component`（如 `ESP32`、`STM32G474`、`SMPS-24V300W`）、`doc_category`（`datasheet` | `errata` | `dvt_spec` | `sop`）、`rev_version`（如 `v3.0`、`v3.1`、`Rev1`、`Rev2`）、`effective_status`（`active` | `superseded`）、`source_url`（公开官方来源 URL）、`license_note`、`created_at` (`TIMESTAMPTZ`)。
2. **`doc_chunks`**（版本隔离向量切片表）：
   - `chunk_id` (PK)、`doc_id` (FK → `controlled_docs`)、`target_component`、`rev_version`、`doc_category`、`page_num`（PDF 物理页码，正整数）、`section_ref`、`content`（公开官方短摘录）、`embedding` (**锁定 `vector(384)`**)。
   - **离线确定性 384 维哈希向量规范**：对归一化后的词/字符 3-gram 计算 `sha256` 映射到 384 维符号桶并做 L2 归一化，保证 CI 与无外部 Embedding 服务时 100% 可复现。
3. **`diagnose_jobs`**（诊断与发版门禁任务主表）：
   - `job_id` (PK, UUID)、`idempotency_key` (UNIQUE)、`job_type`（`esp32_panic` | `smps_dvt_release`）、`target_component`、`rev_version`、`input_payload` (`JSONB`)、`current_state`（生命周期态：`INIT` | `PARSE_INPUT` | `FAST_RULE_CHECK` | `DOC_RETRIEVE` | `SYNTHESIZE` | `GATE_DECIDE` | `COMPLETED` | `FAILED`）、`gate_decision`（机器门控结论：`PENDING` | `PASS` | `NEEDS_REVIEW` | `FALLBACK`）、`final_human_decision`（人工终审结论，可空：`APPROVED` | `REJECTED` | `PATCHED`）、`result_payload` (`JSONB`)、`created_at`、`updated_at`。
4. **`job_events`**（不可变状态机事件流表，供 SSE 断线续播）：
   - `event_id` (`BIGSERIAL` PK)、`job_id` (FK → `diagnose_jobs`)、`step_name`、`event_type`（`state_changed` | `rule_hit` | `tool_called` | `gate_decided` | `review_recorded` | `error`）、`payload` (`JSONB`)、`created_at`。
5. **`review_decisions`**（人工复核与审批记录表）：
   - `review_id` (PK, UUID)、`job_id` (FK → `diagnose_jobs`)、`reviewer`、`decision`（`APPROVED` | `REJECTED` | `PATCHED`）、`correction_notes`、`promoted_to_golden` (`BOOLEAN`)、`created_at`。
   - **审计不可变约束**：`POST /review` 只新增 `review_decisions` 记录并更新 `diagnose_jobs.final_human_decision`，**严禁覆写原始机器 `gate_decision` 与 `result_payload`**。
6. **`golden_cases`**（记忆飞轮与离线对抗评测集表）：
   - `case_id` (PK)、`source_job_id` (nullable FK)、`scenario_type`（`errata_hit` | `version_mismatch` | `dvt_redline` | `incomplete_panic` | `hallucination_trap`）、`input_payload` (`JSONB`)、`expected_decision`（`PASS` | `NEEDS_REVIEW` | `FALLBACK`）、`expected_citations` (`JSONB`)、`created_at`。

### 种子语料与版本配对要求（开源版权合规）
- 仅存放公开官方文档的**精简短摘录**并记录 `source_url` 与许可说明，不囤积整本第三方 PDF；
- 必须成对预置 `active` 与 `superseded` 版本（例如：ESP32 芯片 `v3.0` 旧版 Errata vs `v3.1` 现行 Errata；SMPS Datasheet `Rev1` 废弃版 vs `Rev2` 现行版），确保版本隔离检索与对抗评测真实成立。

---

## 3. 核心契约、确定性护栏与业务引擎

### 3.1 `input_payload`、`result_payload` 与 BOM 契约（Pydantic v2 强校验）
- **BOM 最小字段集（CSV / JSON 通用）**：
  - `refdes: str`（位号，如 `Q1`、`C12`）
  - `part_number: str`（料号）
  - `manufacturer: str`
  - `value: str`（参数值）
  - `package: str`（封装）
  - `criticality: Literal["standard", "key", "safety"]`（安规件 `safety` / 关键件 `key` / 普通件 `standard`）
  - `alternates: list[str]`（允许的替代料号白名单）
  - **BOM 确定性规则**：`criticality == "safety"` 发生料号变更 → **`FALLBACK`**（硬红线阻断）；`criticality == "key"` 变更且新料号不在 `alternates` 白名单内 → **`NEEDS_REVIEW`**；其余放行。
- **`input_payload`（按 `job_type` 判别联合）**：
  - `esp32_panic`：`raw_log: str`、`chip_rev: str`、`idf_version: str`、`release_action: bool = False`；
  - `smps_dvt_release`：`measurements: dict[str, float]`（10 项 DVT 实测指标）、`bom_diff: list[BomChangeItem]`（可选）、`spec_rev: str`、`release_action: bool = True`。
- **`result_payload`（统一输出契约）**：
  - `decision: Literal["PASS", "NEEDS_REVIEW", "FALLBACK"]`
  - `findings: list[str]`（结构化诊断结论）
  - `citations: list[{doc_id: str, rev_version: str, page_num: int, section_ref: str, excerpt: str}]`
  - `rule_hits: list[{rule_id: str, severity: Literal["hard", "warn"], message: str}]`
  - `mode: Literal["offline_deterministic", "live_llm"]`
  - `fast_path: bool`（是否由硬规则快通道直接拦截、跳过大模型调用）

### 3.2 版本隔离混合检索与参数化只读工具集
- **硬过滤优先（`services/rd_gate/retrieval/`）**：所有查询强制绑定 `(target_component, rev_version)` 且关联 `controlled_docs.effective_status = 'active'`，结合 PostgreSQL 关键词匹配 + `pgvector` 余弦相似度（RRF 融合），每条结果必须带 `(doc_id, rev_version, page_num, section_ref)`；无有效锚点直接过滤。
- **参数化只读工具集（`services/rd_gate/tools/`）**：严禁模型生成自由 SQL 或调用写接口；仅暴露强类型只读查询函数：`get_active_doc_versions`、`search_controlled_docs`、`lookup_errata_by_code`、`get_job_history`。

### 3.3 纯领域解析、快通道与确定性三态门控（`services/rd_gate/domain/`，零外部 IO）
- **ESP32 串口 Panic 解析器**：确定性正则解析 ESP-IDF v4.x / v5.x 常见格式，提取 `core_id`、`guru_reason`、`exccause`、`pc`、`backtrace_addrs`、`chip_rev`、`idf_version`；缺少核心异常码或关键寄存器时显式置 `parse_incomplete = True`（不做 ELF 符号化）。
- **开关电源 DVT 与 BOM 硬规则**：10 项指标硬红线（`dead_time_ns >= 120`、`hipot_leakage_ma <= 1.0`、`output_ripple_mvpp <= 120.0` 等）+ BOM 安全/关键件规则；命中已知硬红线或精确已知 Errata 特征码时走 **Fast-Path 直接产出结论，跳过大模型**。
- **确定性三态门控（零主观浮点置信度）**：
  - **`FALLBACK`（强制阻断）**：满足任一即触发——输入残缺（`parse_incomplete`）/ 命中任一 `hard` 规则 Veto / 目标版本无 `active` 受控文档 / 缺少有效受控文档页码引用 / 模型输出 JSON Schema 校验失败；
  - **`NEEDS_REVIEW`（人工复核）**：无 `FALLBACK` 条件，但命中以下任一确定性规则——① DVT 指标落入预警带（`warn`）；② BOM 关键件（`key`）发生白名单外变更；③ 检索有效受控证据 `< 2` 条；④ `release_action == True`（发版类强制人工签收）；
  - **`PASS`**：不触发 `FALLBACK` 与 `NEEDS_REVIEW`，结构化解析完整、全部硬规则通过且具备有效版本匹配页码引用。

### 3.4 状态机转移表（`current_state` 与 `gate_decision` 解耦）
- `INIT → PARSE_INPUT → FAST_RULE_CHECK → (命中快通道直接跳 GATE_DECIDE) / DOC_RETRIEVE → SYNTHESIZE → GATE_DECIDE → COMPLETED`；
- 任意不可恢复系统异常（如 DB 故障）转 `FAILED` 并写入 `error` 事件；
- `COMPLETED` 时 `gate_decision` 锁定为 `PASS` / `NEEDS_REVIEW` / `FALLBACK`；后续 `POST /review` 仅记录人工审签结果到 `review_decisions` 与 `final_human_decision`，不改变已完成任务的 `current_state` 与原始 `gate_decision`。

---

## 4. FastAPI 持久化接口、SSE 断线续传与 `ModelRouter`

- **安全与暴露边界**：默认绑定 `127.0.0.1`；环境变量 `RD_GATE_API_KEY` 非空时，对写操作端点（`POST /api/v1/jobs`、`POST /api/v1/jobs/{id}/review`）启用 `X-API-Key` 校验；`RD_GATE_CORS_ORIGINS` 控制 CORS 白名单。
- **核心端点（`services/rd_gate/api/`）**：
  - `GET /healthz`：检查 FastAPI 与 PostgreSQL 连通性。
  - `POST /api/v1/jobs`：接收 `idempotency_key` 与输入载荷；同 key 同 payload 幂等返回原 `job_id`（同 key 不同 payload 返回 `409 Conflict`）；否则落库 `INIT` 并交由单 worker 后台执行器按步写入 `job_events`（启动时自动扫描未终态 Job 配合 `FOR UPDATE SKIP LOCKED` 续跑）。
  - `GET /api/v1/jobs/{job_id}`：返回任务状态、门控决策、人工复核态、`result_payload` 与事件列表。
  - `GET /api/v1/jobs/{job_id}/events`：SSE 端点，支持 `Last-Event-ID`（及 query `after_event_id`）断线续播与心跳保活，推送至任务终态后自动关闭。
  - `POST /api/v1/jobs/{job_id}/review`：提交人工审核结论并可选写入 `golden_cases`。
- **`ModelRouter` 契约（`services/rd_gate/llm/router.py`）**：
  - 环境变量：`RD_GATE_LLM_MODE`（`offline_deterministic` 默认 | `openai_compatible`）、`RD_GATE_LLM_BASE_URL`、`RD_GATE_LLM_API_KEY`、`RD_GATE_MODEL_FAST`、`RD_GATE_MODEL_STRONG`、`RD_GATE_LLM_TIMEOUT_SECONDS`（默认 30）、`RD_GATE_LLM_MAX_RETRIES`（默认 1）；
  - 模型输出必须通过 Pydantic JSON Schema 校验；校验失败重试 1 次仍失败直接转 `FALLBACK`。

---

## 5. 离线对抗评测套件（`services/rd_gate/evals/`）

构建 **16–20 条结构化对抗用例**，运行 `Baseline（无版本隔离 + 无硬规则）` vs `Guardrail（完整版本隔离 + 硬规则 + 三态门控）` 量化对比：
1. **版本错配拦截率**：要求 100%（旧版 `superseded` 文档零进入有效引用）；
2. **硬红线拦截率**：要求 100%（死区/耐压/纹波/安规 BOM 变更全部 `FALLBACK`）；
3. **编造率（机械定义）**：要求 0%——所有非 `FALLBACK` 结论的每条 `citation` 必须在受控文档集合中存在匹配的 `(doc_id, rev_version, page_num)`，缺有效引用却给出非 `FALLBACK` 结论即计为编造；`hallucination_trap` 用例必须全部落入 `FALLBACK`；
4. **有效页码溯源覆盖率**：非 `FALLBACK` 结论 100% 带有效页码锚点；
5. **快通道直出占比**：记录命中快通道跳过大模型的比例。

---

## 6. v1.0 原子开发切片清单（Slice 13–17）

> **关于 `allowed_files` 的重要说明**：本节中 `Slice 14–17` 使用的 `**` 仅作规划范围示意；实际派发给执行 Agent 并交给 `harness check` 验收的 `TASK-SPEC`，**必须将 `allowed_files` 逐文件精确枚举**（`harness check` 不展开 glob）。`Slice 13` 已预先列出精确文件清单，并明确**豁免 `no_new_dependencies`**（本片专门用于添加 `platform` 可选依赖组）。

### Slice 13：PG16 底座、可选依赖组、6 张核心表、公开种子、本地一键启动与 CI/边界门禁
- **目标**：
  - 在 `pyproject.toml` 新增 `[project.optional-dependencies] platform`（DB 驱动锁定 `psycopg[binary,pool]` v3 异步连接/连接池，避免阻塞 FastAPI async SSE 事件循环）与 `[tool.pytest.ini_options] pythonpath = ["."]`；
  - 更新 `.gitignore` 忽略 `.env`、`.env.*`（保留 `!.env.example`）；
  - 更新 `.github/workflows/ci.yml`：安装 `--extra platform`、`mypy --strict src services`，并接入 `pgvector/pgvector:pg16` service container 跑真实 PG 冒烟测试；
  - 同步 `AGENTS.md` 中的 `mypy --strict src services` 命令；
  - `docker-compose.yml` 本片先仅定义 `db`（`pgvector/pgvector:pg16`，`Dockerfile` 与 `app` 放 Slice 16；CI 与 Docker `pg16` 始终为权威验证基线，本地开发兼容已运行的 PG 16–18 + `pgvector`）；
  - 实现 `services/rd_gate/db/` 手写幂等 SQL 迁移（6 张表、`vector(384)`、`schema_migrations`）与 `services/rd_gate/seeds/controlled_docs.json`（同文件包含 `docs` 与 `chunks` 公开官方短摘录，成对 `active` + `superseded` 版本；`embedding` 不预存，由 loader 写入时用确定性 384 维哈希向量实时生成）；
  - 新增本地一键启动/停止脚本 `scripts/dev_up.sh` 与 `scripts/dev_down.sh`（严禁硬编码用户名、密码或本机绝对路径）：① 若 `.env` 不存在则从 `.env.example` 复制且不覆盖已有 `.env`；② 优先使用 `RD_GATE_DATABASE_URL`，否则按「已运行的本机 PostgreSQL（探测 PATH / `Postgres.app` / Homebrew 且校验 `vector` 扩展）→ `docker info` 可用时 `docker compose up -d db` → 均不可用时打印安装指引并非零退出」执行；③ 幂等建库、跑迁移与种子加载并打印启动命令；并在 `README.md` 补充最小「本地一键启动」小节；
  - 增加 `tests/unit/test_core_isolation.py` 机械扫描 `src/spec_agent_harness/` 零导入 `services`，以及 `RD_GATE_TEST_DATABASE_URL` 条件触发的 PG 冒烟测试。
- **精确可变动文件清单（可直接用于 Slice 13 `TASK-SPEC`）**：
  - `.gitignore`
  - `.env.example`
  - `.github/workflows/ci.yml`
  - `AGENTS.md`
  - `README.md`
  - `pyproject.toml`
  - `uv.lock`
  - `docker-compose.yml`
  - `scripts/dev_up.sh`
  - `scripts/dev_down.sh`
  - `services/__init__.py`
  - `services/rd_gate/__init__.py`
  - `services/rd_gate/config.py`
  - `services/rd_gate/db/__init__.py`
  - `services/rd_gate/db/migrations.py`
  - `services/rd_gate/db/schema.sql`
  - `services/rd_gate/seeds/__init__.py`
  - `services/rd_gate/seeds/controlled_docs.json`
  - `tests/unit/test_core_isolation.py`
  - `tests/unit/test_rd_gate_schema.py`
- **验收标准**：`uv run ruff check . && uv run ruff format --check . && uv run mypy --strict src services && uv run pytest` 全绿；`docker compose config` 与 `bash -n scripts/dev_up.sh && bash -n scripts/dev_down.sh` 通过；设置 `RD_GATE_TEST_DATABASE_URL` 时真实 PG 建表与种子写入冒烟通过（未设置时干净 skip）。

### Slice 14：版本隔离混合检索、双语术语扩展与参数化只读工具集
- **目标**：
  - 修正种子与向量基线：重写 `services/rd_gate/seeds/controlled_docs.json` 中 `superseded` 版本 chunk 为核验过的真实版本差异内容（无法核验差异的条目删掉重复 chunk 仅留元数据）；升级 `services/rd_gate/seeds/__init__.py` 的 `hash_embedding` 为同脚本切分（ASCII 词 + 3-gram，CJK 2-gram + 单字，禁止跨脚本粘连）并统一 `float32` 归一化精度以对齐 `pgvector float4`；新增极简版本化双语术语表 `services/rd_gate/seeds/terminology.json` 供关键词通道做确定性跨语言扩展（保持精简、不过度设计）；
  - 实现 `services/rd_gate/retrieval/`（PG `pgvector` + 关键词 RRF 混合检索 + `float32` 内存测试后端），**强制 `INNER JOIN controlled_docs` 并以父表 `(target_component, rev_version, effective_status='active')` 为唯一过滤真源**（子表冗余列仅作索引辅助），强制返回 `(doc_id, rev_version, page_num, section_ref)`；
  - 实现 `services/rd_gate/tools/` 参数化只读工具集。
- **规划范围（执行 Spec 逐文件展开）**：`services/rd_gate/seeds/__init__.py`、`services/rd_gate/seeds/controlled_docs.json`、`services/rd_gate/seeds/terminology.json`、`services/rd_gate/retrieval/**`、`services/rd_gate/tools/**`、`tests/unit/test_rd_gate_schema.py`、`tests/unit/test_rd_gate_retrieval.py`、`tests/unit/test_rd_gate_tools.py`。
- **验收标准**：跨版本文档 0 泄露、同名/同组件跨版本 chunk 余弦 `< 0.999`、篡改子表冗余列仍按父表严格拦截、中文核心术语与英文查询均可确定性召回、缺页码锚点被过滤、全量门禁全绿。

### Slice 15：ESP32 Panic 解析器、开关电源 DVT / 非标脏 BOM 容差硬规则与确定性三态门控
- **目标**：实现 `services/rd_gate/domain/`（严格零外部 IO）：
  - ESP-IDF v4.x/v5.x 串口 Panic 解析器；
  - 新增版本化阈值种子 `services/rd_gate/seeds/dvt_limits.json`（由外围加载后作为纯数据结构传入 `domain/`），独立实现开关电源 DVT 硬规则（配与 `examples/stm32-smps-dvt/` 的数值一致性测试）；
  - **非标脏 BOM 规范化提取与电气容差硬校验**（吸收 NPI 前道思路：从混乱 CSV/备注文本中确定性正则提取 MPN、封装、耐压/容差等关键参数；替代器件耐压低于原设计或 `safety` 安规件变更直接 `FALLBACK`，`key` 关键件白名单外变更 `NEEDS_REVIEW`）；
  - 快通道匹配器与确定性三态门控；
  - 新增 `tests/unit/test_domain_purity.py`，复用 AST 扫描机械守卫 Core 与 Platform 两处 `domain/` 零外部 IO 红线。
- **规划范围（执行 Spec 逐文件展开）**：`services/rd_gate/domain/**`、`services/rd_gate/seeds/dvt_limits.json`、`tests/unit/test_domain_purity.py`、`tests/unit/test_esp32_panic_parser.py`、`tests/unit/test_rd_gate_rules.py`。
- **验收标准**：覆盖 IDF v4/v5 Panic 正常与残缺日志、脏 BOM 备注抽取、死区/耐压/安规 BOM 降额 `FALLBACK`、关键件 BOM 与 DVT 预警 `NEEDS_REVIEW`、与 `examples/stm32-smps-dvt/` 规则数值一致性校验及 `domain/` 零 IO AST 守卫全绿。

### Slice 16：显式状态机、FastAPI 持久化服务、SSE 断线续播、`ModelRouter` 与容器化
- **目标**：实现 `services/rd_gate/workflows/`（状态机 + 单 worker 启动恢复 + `FOR UPDATE SKIP LOCKED`）、`services/rd_gate/llm/router.py`（含 `offline_deterministic` 模式与 JSON Schema 校验）、`services/rd_gate/api/app.py`（全部 5 个端点 + 可选 `X-API-Key` + CORS）、`Dockerfile` 并在 `docker-compose.yml` 补齐 `app` 服务。
- **规划范围（执行 Spec 逐文件展开）**：`Dockerfile`、`docker-compose.yml`、`services/rd_gate/workflows/**`、`services/rd_gate/llm/**`、`services/rd_gate/api/**`、`tests/integration/test_rd_gate_api.py`。
- **验收标准**：验证 `idempotency_key` 同载荷幂等与异载荷 `409`、SSE `Last-Event-ID` 断线续播、`/review` 写 `golden_cases` 且不覆写原始 `gate_decision`、CI 内真实 PG16 + FastAPI 集成测试全绿。

### Slice 17：离线对抗评测闭环 + `web/` 双模审核台与 `v1.0.0` 发布收口
- **目标**：
  - 实现 `services/rd_gate/evals/`（16–20 条对抗用例，输出 Baseline vs Guardrail 量化对比报告）；
  - 在 `web/` 增加可选「实时服务模式」（默认关闭，仅本地 dev 或显式配置 `VITE_RD_GATE_API_BASE` 启用，避免 GitHub Pages HTTPS 混合内容报错），100% 保留静态离线 Demo 与本地导入模式；
  - 更新 `README.md`，验证全仓 Python + Web + 隐私扫描全绿，准备打 `v1.0.0` tag。
- **规划范围（执行 Spec 逐文件展开）**：`services/rd_gate/evals/**`、`web/src/**`、`tests/unit/test_rd_gate_evals.py`、`README.md`。
- **验收标准**：对抗评测 4 项硬指标达标（版本错配 0%、硬红线拦截 100%、机械编造率 0%、页码溯源 100%）；Python + `web/` 构建与全仓隐私扫描全绿。
