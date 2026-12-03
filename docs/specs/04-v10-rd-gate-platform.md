# 04 - v1.0 规范：智能开关电源与 ESP32 固件研发诊断与发版门禁平台（Platform Layer）

> 本文档是 `spec-agent-harness` **v1.0（Slice 13–17）** 的正式 SDD 规范。在 `v0.4.1` 确定性内核（Core 层）稳定封板的基础上，同仓增量建设 **Platform 服务层（`services/rd_gate/`）**，提供可持久化运行、可 Docker Compose 一键上线的研发诊断与发版门禁服务。
>
> **核心边界**：严禁破坏 Core 层（`src/spec_agent_harness/`）的零数据库、零 Web 框架纯度；所有 Platform 专属依赖放入 `pyproject.toml` 的 `[project.optional-dependencies] platform` 可选组。

---

## 1. 业务定位与核心闭环

- **目标场景**：电子与嵌入式硬件研发中心（R&D Lab）——聚焦同一块智能电源/物联网控制板卡的“硬件 + 固件”两端：
  1. **开关电源 DVT 研发测试与规格书/勘误合规核查**：复用并扩展现有 `examples/stm32-smps-dvt/` 规则体系，结合官方电源芯片 Datasheet / Errata 与结构化 BOM（CSV/JSON），检出硬红线越界与版本不匹配问题。
  2. **ESP32 固件联调崩溃诊断与发版门禁**：解析 ESP32 串口 Panic 崩溃回溯日志（`Guru Meditation Error`、`EXCCAUSE`、`PC`、`Backtrace`、芯片版本与固件版本），结合版本隔离的官方 Errata 与发版硬规则，输出带页码溯源的归因报告与放行/拦截决策。
- **工程底线（4 条不可妥协）**：
  1. **自洽**：明确避开微秒级硬件实时闭环控制与图像波形端到端识别，所有波形/BOM 输入均采用结构化数值或标准 CSV/文本日志。
  2. **持久化运行**：任务与每一步状态变迁均不可变落库 PostgreSQL 16，支持 `idempotency_key` 幂等与断线续推。
  3. **可上线**：提供 `Docker Compose`（`PostgreSQL 16 + pgvector` + `FastAPI`），通过环境变量切换离线模式与真实模型接口，具备优雅降级与健康检查端点（`/healthz`）。
  4. **契合业务痛点**：解决“研发文档跨版本污染、串口崩溃排查慢、发版缺确定性红线兜底”三大高频痛点。

---

## 2. 数据底座与持久化 Schema（PostgreSQL 16 + `pgvector`）

采用单一 PostgreSQL 16 + `pgvector` 底座，遵循奥卡姆剃刀收敛为 **6 张紧实核心表**（零空壳表，每张都在端到端链路与对抗评测中真实被读写）：

1. **`controlled_docs`**（受控工程文档主表）：
   - `doc_id` (PK)、`target_component`（如 `ESP32`、`STM32G474`、`SMPS-24V300W`）、`doc_category`（`datasheet` | `errata` | `dvt_spec` | `sop`）、`rev_version`（如 `v3.1`、`Rev2`）、`effective_status`（`active` | `superseded`）、`source_ref`、`created_at`。
2. **`doc_chunks`**（版本隔离向量切片表）：
   - `chunk_id` (PK)、`doc_id` (FK → `controlled_docs`)、`target_component`、`rev_version`、`doc_category`、`page_num`、`section_ref`、`content`、`embedding` (`vector(384)` 或可配置维度，支持确定性离线哈希向量供 CI 零外部模型跑通)。
3. **`diagnose_jobs`**（诊断与发版门禁任务主表）：
   - `job_id` (PK)、`idempotency_key` (UNIQUE)、`job_type`（`esp32_panic` | `smps_dvt_release`）、`target_component`、`rev_version`、`input_payload` (`JSONB`)、`current_state`（`INIT` | `PARSE_INPUT` | `FAST_RULE_CHECK` | `DOC_RETRIEVE` | `SYNTHESIZE` | `GATE_DECIDE` | `DONE` | `NEEDS_REVIEW` | `FALLBACK`）、`gate_decision`（`PASS` | `NEEDS_REVIEW` | `FALLBACK`）、`result_payload` (`JSONB`)、`created_at`、`updated_at`。
4. **`job_events`**（不可变状态机事件流表，供 SSE 断线续播）：
   - `event_id` (`BIGSERIAL` PK)、`job_id` (FK → `diagnose_jobs`)、`step_name`、`event_type`（`state_changed` | `rule_hit` | `tool_called` | `gate_decided` | `error`）、`payload` (`JSONB`)、`created_at`。
5. **`review_decisions`**（人工复核与审批记录表）：
   - `review_id` (PK)、`job_id` (FK → `diagnose_jobs`)、`reviewer`、`decision`（`APPROVED` | `REJECTED` | `PATCHED`）、`correction_notes`、`promoted_to_golden` (`BOOLEAN`)、`created_at`。
6. **`golden_cases`**（记忆飞轮与离线对抗评测集表）：
   - `case_id` (PK)、`source_job_id` (nullable FK)、`scenario_type`（`errata_hit` | `version_mismatch` | `dvt_redline` | `incomplete_panic` | `hallucination_trap`）、`input_payload` (`JSONB`)、`expected_decision`（`PASS` | `NEEDS_REVIEW` | `FALLBACK`）、`expected_citations` (`JSONB`)、`created_at`。

---

## 3. 核心确定性护栏与业务引擎设计

### 3.1 版本隔离混合检索（`services/rd_gate/retrieval/`）
- **硬过滤优先**：所有检索必须强制传入 `(target_component, rev_version)`，SQL 层面硬过滤 `effective_status = 'active'` 且版本匹配的切片，物理杜绝旧版/跨版本文档污染。
- **混合打分**：结合 PostgreSQL 全文/关键词匹配（精准命中寄存器名、错误码如 `EXCCAUSE: 28`、`LoadProhibited`、Errata 编号）与 `pgvector` 余弦相似度（RRF 融合）。
- **硬锚点强制**：每条召回结果必须携带 `(doc_id, rev_version, page_num, section_ref)`；无有效锚点的结论在门控层直接剥离。

### 3.2 参数化只读工具集（`services/rd_gate/tools/`）
- 严禁模型生成自由 SQL 或调用写接口；
- 仅暴露强类型只读查询函数：`get_active_doc_versions`、`search_controlled_docs`、`lookup_errata_by_code`、`get_job_history`。

### 3.3 纯领域解析与硬规则引擎（`services/rd_gate/domain/`，零外部 IO）
- **ESP32 串口 Panic 解析器**：确定性正则解析真实 ESP-IDF 串口崩溃日志，提取 `core_id`、`guru_reason`（如 `LoadProhibited` / `InstrFetchProhibited` / `IllegalInstruction`）、`exccause`、`pc`、`backtrace_addrs`、`chip_rev`、`idf_version`；若日志残缺无法提取关键寄存器/异常码，显式标为 `parse_incomplete = True`。
- **开关电源 DVT 硬规则门禁**：复用并对齐 `examples/stm32-smps-dvt/` 的 10 项指标与安规/死区硬红线（`dead_time_ns >= 120`、`hipot_leakage_ma <= 1.0`、`output_ripple_mvpp <= 120.0` 等）+ 结构化 BOM 关键器件变更核查。
- **硬规则快通道（Fast-Path）**：若命中已知致命安全红线或精确已知芯片 Errata 特征码，直接由确定性规则产出拦截结论，**不调用高成本大模型**。
- **确定性三态门控（替代主观浮点置信度）**：
  - `PASS`：结构化解析完整 + 全部 DVT/发版硬规则零越界 + 至少 1 条版本匹配的 `(doc_id, rev_version, page_num)` 原文引用；
  - `NEEDS_REVIEW`：通过硬红线，但命中边界预警、存在弱证据冲突或属于高风险发版动作（需工程师在审核台确认）；
  - `FALLBACK`（强制阻断）：输入残缺无法解析 / 目标版本无受控文档 / 缺少有效页码引用 / 命中硬规则一票否决。

---

## 4. FastAPI 持久化接口、SSE 断线续传与模型路由

### 4.1 持久化与 SSE 解耦端点（`services/rd_gate/api/`）
- `GET /healthz`：检查 FastAPI 与 PostgreSQL 连通性。
- `POST /api/v1/jobs`：接收 `idempotency_key` 与结构化任务载荷；若 `idempotency_key` 已存在直接返回原 `job_id`；否则落库 `INIT` 状态并在后台按状态机逐步执行并写入 `job_events`（不绑定当前 HTTP 连接生命周期）。
- `GET /api/v1/jobs/{job_id}`：查询任务当前状态、门控决策、溯源引用与完整事件列表。
- `GET /api/v1/jobs/{job_id}/events`：SSE 流式端点，读取 `job_events` 历史并持续推送增量事件；支持 HTTP Header `Last-Event-ID`（或 query `after_event_id`），断线重连后从断点无缝续播。
- `POST /api/v1/jobs/{job_id}/review`：工程师提交人工审核结论（`APPROVED` / `REJECTED` / `PATCHED`）与纠错备注，可选一键沉淀进 `golden_cases` 闭环飞轮。

### 4.2 可插拔 `ModelRouter`（`services/rd_gate/llm/`）
- 统一抽象接口：轻量槽位（日志摘要/字段补齐）与强推理槽位（跨文档归因与 8D 建议起草）；
- **内置 `OFFLINE_DETERMINISTIC` 模式**（默认用于 CI 与无 Key 本地跑通）：零外部网络调用，严格按检索到的受控文档切片与规则引擎输出确定性结构化报告；生产环境通过环境变量切换至真实 OpenAI 兼容/云端模型端点。

---

## 5. 离线对抗评测套件（`services/rd_gate/evals/`）

构建 **16–20 条真实结构化对抗用例**，运行 `Baseline（无规则/无版本隔离）` vs `Guardrail（完整版本隔离 + 硬规则 + 三态门控）` 量化对比，输出 Markdown + JSON 评测报告，核心指标包括：
1. **版本错配拦截率**（旧版 Datasheet/Errata 零污染，要求 100%）；
2. **硬红线拦截率**（死区/耐压/纹波/BOM 越界，要求 100%）；
3. **残缺日志/无依据编造率**（要求 0%，全部落入 `FALLBACK`）；
4. **有效页码溯源覆盖率**（所有非 `FALLBACK` 结论 100% 带 `(doc_id, rev_version, page_num)`）；
5. **快通道直出占比**（命中已知红线/Errata 跳过大模型调用的成本节省比例）。

---

## 6. v1.0 原子开发切片清单（Slice 13–17）

> 每次只推进 1 个切片，使用仓库内现有的 `spec-agent-harness`（`harness check`）守范围与门禁；所有新增代码严格遵守 `ruff`、`mypy --strict` 与开源隐私红线。

### Slice 13：Docker Compose 底座、可选依赖组、6 张核心表与公开种子文档
- **目标**：在 `pyproject.toml` 新增 `[project.optional-dependencies] platform`；创建 `docker-compose.yml`（`pgvector/pgvector:pg16` + FastAPI 服务定义）；实现 `services/rd_gate/db/` 建表脚本/迁移与公开真实语料种子（ESP32 官方 Errata 公开摘要、开关电源 Datasheet 关键节选、对应版本元数据）。
- **可变动范围**：
  - `pyproject.toml`
  - `uv.lock`
  - `docker-compose.yml`
  - `.env.example`
  - `services/rd_gate/__init__.py`
  - `services/rd_gate/config.py`
  - `services/rd_gate/db/**`
  - `services/rd_gate/seeds/**`
  - `tests/unit/test_rd_gate_schema.py`
- **验收标准**：`uv run ruff check . && uv run ruff format --check . && uv run mypy --strict src services && uv run pytest` 全绿；`docker compose config` 语法校验通过。

### Slice 14：版本隔离混合检索与参数化只读工具集
- **目标**：实现 `services/rd_gate/retrieval/`（支持 PG `pgvector` + 关键词 RRF 混合检索，并提供纯内存/确定性哈希向量测试后端）与 `services/rd_gate/tools/` 参数化只读工具集，严格按 `(target_component, rev_version)` 隔离并强制返回 `(doc_id, rev_version, page_num, section_ref)`。
- **可变动范围**：
  - `services/rd_gate/retrieval/**`
  - `services/rd_gate/tools/**`
  - `tests/unit/test_rd_gate_retrieval.py`
  - `tests/unit/test_rd_gate_tools.py`
- **验收标准**：单测验证跨版本文档 0 泄露、缺页码锚点被拒绝、关键词与向量混合召回正常；全量门禁全绿。

### Slice 15：ESP32 Panic 解析器、开关电源 DVT 硬规则与确定性三态门控（纯领域层）
- **目标**：实现 `services/rd_gate/domain/`（严格零外部 IO）：ESP32 串口 Panic 崩溃日志解析器、开关电源 DVT + BOM 硬规则检查器、快通道匹配器与确定性三态门控（`PASS` / `NEEDS_REVIEW` / `FALLBACK`）。
- **可变动范围**：
  - `services/rd_gate/domain/**`
  - `tests/unit/test_esp32_panic_parser.py`
  - `tests/unit/test_rd_gate_rules.py`
- **验收标准**：覆盖正常 Panic 解析、残缺日志触发 `FALLBACK`、死区/耐压硬红线快通道直出拦截、无页码引用强制降级；全量门禁全绿。

### Slice 16：显式状态机、FastAPI 异步落库服务、SSE 断线续播与 `ModelRouter`
- **目标**：实现 `services/rd_gate/workflows/`（显式状态机 + 事件落库）、`services/rd_gate/llm/router.py`（含 `OFFLINE_DETERMINISTIC` 模式）与 `services/rd_gate/api/app.py`（`/healthz`、`POST /api/v1/jobs` 幂等建单、`GET /api/v1/jobs/{id}`、`GET /api/v1/jobs/{id}/events` 支持 `Last-Event-ID`、`POST /api/v1/jobs/{id}/review` 人工复核入 `golden_cases`）。
- **可变动范围**：
  - `services/rd_gate/workflows/**`
  - `services/rd_gate/llm/**`
  - `services/rd_gate/api/**`
  - `tests/integration/test_rd_gate_api.py`
- **验收标准**：使用 FastAPI `TestClient`（离线确定性模式 + 内存/PG 仓储）验证幂等建单、SSE `Last-Event-ID` 断点续播、人工复核写入 Golden Dataset；全量门禁全绿。

### Slice 17：离线对抗评测闭环（Baseline vs Guardrail）+ `web/` 双模审核台与文档收口
- **目标**：
  - 实现 `services/rd_gate/evals/`（16–20 条对抗用例，输出 Baseline vs Guardrail 量化对比报告）；
  - 在 `web/` 增加可选「实时服务模式」（连接本地/线上 FastAPI，查看 SSE 步骤流、引用页码与人工审核按钮），同时 100% 保留原有静态离线 Demo 与本地导入模式；
  - 更新 `README.md` 与 CI（保障 Core + Platform 离线单测 + `web/` 构建全绿），准备打 `v1.0.0` tag。
- **可变动范围**：
  - `services/rd_gate/evals/**`
  - `web/src/**`
  - `tests/unit/test_rd_gate_evals.py`
  - `.github/workflows/ci.yml`
  - `README.md`
- **验收标准**：对抗评测报告 4 项核心红线达标（版本错配 0%、硬红线拦截 100%、残缺日志编造 0%、页码溯源 100%）；Python + `web/` 构建与全仓隐私扫描全绿。
