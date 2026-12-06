# spec-agent-harness

> **在线审计控制台**：<https://icewinc.github.io/spec-agent-harness/> —— 打开即可查看 3 个真实录制的运行轨迹；也可以导入你自己用 `harness export-ui` 生成的 `runs_bundle.json`，数据仅在浏览器本地处理。

一个面向单人/小团队的 **Spec 驱动多模型 Agent 协作编排与门禁框架（Local-First Harness）**。

核心目标：把“**探索压缩（Scout & Compress）→ 强规划冻结契约（Frozen Spec）→ 切片执行（Slice Execution）→ 确定性硬门禁与熔断升级（Hard Gates & Circuit Breaker）→ 强审 Diff（Sandwich Review）**”方法论，沉淀为一套可确定性校验、可由本地 Agent 逐步开发演进的轻量工程底座。

## 为什么做这个项目

在混合使用强模型（规划/审查）与廉价/本地执行模型（编码/填空）时，单纯靠 Prompt 约束往往会失控：执行模型会偷偷改范围外文件、引入未授权依赖、在报错里盲目重试消耗上下文。

本项目把原本靠“口头约定”的协作规范变成**机器可校验的确定性护栏**：

- **Spec 即契约**：每张任务单携带结构化 YAML Frontmatter（`allowed_files`、`gate_commands`、`tier` 等），供脚本直接解析校验。
- **Git 级范围锁**：通过 `git diff` / `git status` 硬检查改动范围，杜绝“Prompt 嘴上答应、代码越界修改”。
- **分层熔断机制**：区分“可自愈的机械报错（如格式/类型小错）”与“红线违规（越界改动/重复同一错误）”，避免频繁误熔断或无限死循环。
- **标准化升级包**：一旦触发熔断，自动打包 `Spec + git diff + stderr + 门禁报告` 为一份紧凑的 Escalation Packet，直接抛给强模型诊断。

## 核心能力（已实现）

| 能力 | 模块 | 说明 |
| --- | --- | --- |
| Spec 契约解析 | `domain/spec.py` | 解析 TASK-SPEC YAML Frontmatter，校验必填项、tier、路径白名单（拒绝绝对路径与 `..` 逃逸）与门禁命令 |
| 四段式状态机 | `domain/state_machine.py` | `IDLE → SCOUT → SPEC → FROZEN → EXECUTE → REVIEW → DONE/REJECTED/FUSE_BLOWN`，零外部 IO |
| Git 范围锁 | `gates/scope_guard.py` | 强制冻结的 40 位 `base_commit`，取已追踪改动 ∪ 未追踪新文件与白名单做差集，越界即硬红线 |
| 确定性门禁执行 | `gates/runner.py` | 串行执行 `gate_commands`，超时控制、输出截断、ANSI 清理与 `sha256[:16]` 归一化错误签名 |
| 运行态与升级包 | `review/escalation.py` | `.harness/runs/<task_id>/state.json` 记录每次 Attempt；熔断时自动生成 `escalation_packet.md` |
| AST 上下文压缩 | `scout/context_pack.py` | 提取目录树、类/函数公共签名、类型注解与 docstring，按预算裁剪成 `context_pack.md` |
| 三明治审查包 | `review/sandwich_pack.py` | 汇总 Frozen Spec + 全绿门禁报告 + 完整 `git diff`，生成 `review_pack.md` 供强模型终审 |
| UI 数据导出 | `review/ui_export.py` | 聚合运行态为 `runs_bundle.json`（Schema v1.0），脱敏并硬拦截本机路径后供静态控制台展示 |
| 网表差异审查（v1.2） | `plugins/netlist_diff/`、`scripts/netlist_diff.py` | 标准化 CSV 与真实 KiCad 6/7 `.net`，确定性输出电源轨冲突、未连接引脚、封装不兼容 |
| Pin-to-Pin 合规（v1.2） | `domain/pin_to_pin.py`、`seeds/pin_to_pin.json` | 封装/引脚/耐压/温区/电流/RoHS/安规硬校验，executor 与 evals 同路径 |
| MCP Resources/Tools（v1.3） | `adapters/mcp/` | stdio 只读快照与六个受控工具；原始参数白名单、路径与 run-state 沙箱；Core/Platform 零 MCP 耦合 |

## 快速开始

### 环境要求

- Python `>= 3.11`
- [uv](https://docs.astral.sh/uv/)
- Git

### 安装

```bash
cd spec-agent-harness
uv sync
uv run harness --help
```

也可以把 CLI 安装为独立命令：`uv tool install --editable .`，之后直接使用 `harness <command>`。

### 一个最小闭环

**1. 探索压缩：生成上下文包**

```bash
uv run harness scout src/spec_agent_harness/domain -o context_pack.md
```

默认最多 12,000 字符，可用 `--max-chars` 调整。输出包含文件树、公共签名、类型注解与 docstring，适合直接喂给规划模型。

**2. 冻结契约：编写 TASK-SPEC**

在**干净工作区**（`git status --porcelain` 为空）获取基线 SHA，并写入 Spec：

```bash
git rev-parse HEAD
```

以 [`docs/templates/task-spec.template.md`](docs/templates/task-spec.template.md) 为模板编写任务单。关键 Frontmatter 字段：

| 字段 | 说明 |
| --- | --- |
| `task_id` | 任务唯一标识，同时作为 `.harness/runs/` 下的目录名 |
| `tier` | `1`（低风险，自动冻结）/ `2` / `3`（需人工签收并走 Phase 4 强审） |
| `base_commit` | 40 位完整 SHA，**必须是冻结值**，动态 ref（如 `HEAD`）会被拒绝 |
| `allowed_files` | 仓库相对 POSIX 路径白名单，清单外任何改动都会触发硬红线 |
| `forbidden_actions` | 硬红线声明（如 `no_new_dependencies`、`no_public_signature_change`） |
| `gate_commands` | 依序执行的确定性门禁命令，不可为空、不可为空白项 |
| `max_mechanical_retries` | 机械错误最大自愈次数（默认 2；红线违规 0 次重试即刻熔断） |
| `gate_timeout_seconds` | 单条门禁命令超时（默认 300 秒） |

**3. 执行门禁：`harness check`**

在目标仓库根目录执行：

```bash
uv run harness check path/to/TASK-001.md
```

流程：解析 Spec → 校验冻结 SHA 与工作区 → Scope Guard → 串行执行门禁命令 → 结构化报告与运行态落盘。退出码约定：`0` 通过、`1` 门禁失败、`2` Spec/Scope 错误。

**4. 强审交付：`harness pack-review`**

最近一次 `check` 通过后：

```bash
uv run harness pack-review path/to/TASK-001.md
```

生成 `review_pack.md`（Frozen Spec + 全绿报告 + 完整 Diff），可直接复制给强模型做架构与隐性风险终审。

**5. 可视化审计（可选）**

```bash
uv run harness export-ui --output runs_bundle.json
```

打开[在线控制台](https://icewinc.github.io/spec-agent-harness/)，点击右上角「导入本地 `runs_bundle.json`」，即可在浏览器里查看四段式状态机、每次 Attempt 的门禁结果、Scope Guard 范围对照与双包预览。导出器会自动脱敏本机路径，并在发现 `/Users/`、`/home/`、`C:\Users\` 时直接报错拦截。

### 产物布局

```text
.harness/runs/<task_id>/
├── state.json              # 状态机、每次 Attempt 的门禁结果与归一化错误签名
├── escalation_packet.md    # 熔断时自动生成
└── review_pack.md          # pack-review 生成
```

`.harness/` 已被 `.gitignore` 忽略，不会进入版本库；所有打包文本在写出前都会做本机路径替换（`<REPO>` / `<HOME>`）与 ANSI 清理。

## 本地一键启动（v1.0 Platform 服务）

v1.0 在同仓新增 **Platform 服务层**（`services/rd_gate/`，FastAPI + PostgreSQL 16 + pgvector），提供开关电源 DVT 与 ESP32 固件崩溃的诊断与发版门禁：

```bash
uv sync --extra platform
bash scripts/dev_up.sh
```

脚本会：

1. 若无 `.env` 则从 `.env.example` 复制（不覆盖已有文件）；
2. 优先使用 `RD_GATE_DATABASE_URL`；否则探测本机 Postgres.app / Homebrew PostgreSQL（需 `vector` 扩展），都不可用时再用 Docker Compose 启动 `pgvector/pgvector:pg16`；
3. 幂等创建数据库、执行手写迁移并加载版本化公开文档种子（成对 `active` / `superseded`，写入时生成确定性 384 维哈希向量）；
4. 打印后续 API 启动命令。

停止脚本启动的 Docker 数据库（本机 PostgreSQL 不会被停止）：

```bash
bash scripts/dev_down.sh
```

真实 PostgreSQL 冒烟测试（未设置时自动跳过）：

```bash
RD_GATE_TEST_DATABASE_URL=postgresql://127.0.0.1:5432/rd_gate_test uv run pytest tests/unit/test_rd_gate_schema.py
```

启动 API 服务（默认绑定 `127.0.0.1`）：

```bash
set -a; source .env; set +a
uv run uvicorn services.rd_gate.api.app:app --host 127.0.0.1 --port 8000
```

| 端点 | 说明 |
| --- | --- |
| `GET /healthz` | 检查 FastAPI 与 PostgreSQL 连通性 |
| `POST /api/v1/jobs` | 提交诊断任务；同 `idempotency_key` 同载荷幂等返回原任务，异载荷返回 `409` |
| `GET /api/v1/jobs/{job_id}` | 任务状态、门控决策、人工复核态、结果与事件流 |
| `GET /api/v1/jobs/{job_id}/events` | SSE 事件流，支持 `Last-Event-ID` / `after_event_id` 断线续播 |
| `POST /api/v1/jobs/{job_id}/review` | 记录人工审签，可选写入 Golden Dataset；不覆写原始机器决策 |

`RD_GATE_API_KEY` 非空时，写端点需要 `X-API-Key`；`RD_GATE_CORS_ORIGINS` 控制 CORS 白名单。
`RD_GATE_LLM_MODE` 默认 `offline_deterministic`，无需任何外部模型凭据。

> 说明：`job_events` 是追加型审计事件流，会如实记录每次执行尝试；进程重启后
> `resume_unfinished` 续跑未终态任务时，可能为同一步骤追加多条 `state_changed`
> 事件。这是有意的设计——事件流保留完整尝试历史，便于复盘，而非仅保留最终快照。

### 离线对抗评测

20 条对抗用例对比「无版本隔离 + 无硬规则」的 Baseline 与完整护栏：

```bash
uv run python -c "from services.rd_gate.evals import run_evaluation; r = run_evaluation(); print(r.model_dump_json(indent=2))"
```

| 指标 | 护栏 | Baseline |
| --- | --- | --- |
| 版本错配泄露率 | 0% | 100% |
| 硬红线拦截率 | 100% | 0% |
| 机械编造率 | 0% | 100% |
| 页码溯源覆盖率 | 100% | — |

### 真实 LLM 三维指标对抗评测（v1.1）

本地 OpenAI 兼容网关实测对比（仅本地手动执行 `scripts/run_live_eval.py`，默认 CI 零联网）：

```bash
uv run python scripts/run_live_eval.py --output .harness/runs/SLICE-20/live_report.json
```

- 模型：workbuddy/deepseek-v4.1-flash（由 `RD_GATE_MODEL_FAST` / `RD_GATE_MODEL_STRONG` 指定，不写密钥）
- 日期：2026-12-06
- 用例数：32（BOM 备注 12 条：换料抽取 10 条 / 90 字段 + 无变更判定 2 条 / 2 判定；对抗门禁 20 条）

| 指标 | Guardrail | 裸模型 Baseline |
| --- | --- | --- |
| Field-level Accuracy (change-only) | 100.0% (90/90) | 97.8% (88/90) |
| No-change 判定准确率 | 100.0% (2/2) | 100.0% (2/2) |
| Provenance Faithfulness | 100.0% (5/5) | 78.9% (15/19) |
| Rule Gate Pass Rate | 100.0% (15/15) | 6.7% (1/15) |

> 说明：
> - **字段抽取口径**：仅对 10 条真实换料备注（`10 × 9 = 90` 字段）计算 `Field-level Accuracy (change-only)`，2 条否定/不确定备注（`FIELD-10`/`FIELD-11`）单列为 `No-change 判定准确率`（各占 1 判定），避免无变更样本放大换料字段分母。使用与 Guardrail 相同抽取约束及显式 `no_change` 输出能力的 Baseline 达到 `97.8% (88/90)`（仅 `FIELD-02` 将料号 `FUSE-250V-5A` 内的 `250V` 误抽为耐压）和 `100.0% (2/2)`；Slice 26 优化 `FIELD-06` 提示词后重跑全量评测，Guardrail 在 `change-only` 上达到 `100.0% (90/90)`（10/10 条全字段命中，含 `FIELD-06` `9/9`），`No-change` 为 `100.0% (2/2)`。
> - **溯源与硬规则门控**：Guardrail 在 `Provenance Faithfulness`（`100.0% (5/5)`，非 `FALLBACK` 结论全部命中受控 `active` 锚点）与 `Rule Gate Pass Rate`（`100.0% (15/15)`，含全部 `dvt_redline` 与 `hallucination_trap`）均达 100%。裸模型 Baseline 虽有相同语料与 `status` 标注，仍在 4 条非 `FALLBACK` 结论（`EVAL-005`/`007`/`016`/`020`）中泄漏 `superseded` 文档（`78.9% (15/19)`），且几乎无法拦截硬红线与幻觉陷阱（`Rule Gate Pass Rate` `6.7% (1/15)`，其中 `dvt_redline` `20.0%`、`hallucination_trap` `0.0%`）。
> - **生产与评测的 citation 口径**：评测的 `Provenance Faithfulness` 只统计模型返回的 citations；生产 `result_payload` 用 `citations_source` 标明来源：`synthesis`（模型 citations）、`retrieval_fallback`（offline/无有效模型 citations 时回退检索证据）、`none`（无任何可用证据）。避免把回退证据误当作模型溯源。

### 控制台实时模式（可选）

静态控制台始终可用，不依赖后端。如需连接本地 Platform API：

```bash
cd web && VITE_RD_GATE_API_BASE=http://127.0.0.1:8000 npm run dev
```

未配置该变量时页面不渲染实时面板，避免 GitHub Pages（HTTPS）请求本地 HTTP 接口触发混合内容限制。

平台规范见 [`docs/specs/04-v10-rd-gate-platform.md`](docs/specs/04-v10-rd-gate-platform.md)。

## 熔断规则

| 情形 | 处理 |
| --- | --- |
| 触碰 `allowed_files` 之外的文件 | 硬红线，0 次重试，立即 `FUSE_BLOWN` |
| 连续 2 次出现完全相同的归一化错误签名 | 立即 `FUSE_BLOWN` |
| 机械错误（格式/类型/测试失败） | 按 `max_mechanical_retries` 自愈，默认 2 次 |
| 重试次数超限 | `FUSE_BLOWN` 并生成 Escalation Packet |
| Tier 1 执行通过 | 直接 `DONE`，跳过 Phase 4 强审 |
| Tier 2/3 执行通过 | 进入 `PHASE_4_REVIEW`，可生成 Sandwich Review Pack |

## 真实业务案例：STM32 开关电源 DVT

[`examples/stm32-smps-dvt/`](examples/stm32-smps-dvt/) 是一个完整可运行的虚构业务工程：基于 `STM32G474`（HRTIM 数字控制）的 `24V / 300W` 数字开关电源模块 DVT 产线判定规则。

- AI 只允许修改 `rules/stm32_smps_dvt_limits.yaml`；`engine/dvt_evaluator.py` 与 `tests/` 是受保护核心；
- 30 条虚构实测样本（16 正常 + 6 边界 + 8 已知不良品），回归门禁强断言**已知不良品漏检数 == 0**；
- 硬红线不可放宽：死区时间 `>= 120 ns`、耐压漏电流 `<= 1.0 mA`、输出纹波 `<= 120 mVpp`。

```bash
cd examples/stm32-smps-dvt
uv run pytest tests/test_dvt_regression.py -q
```

重新生成控制台内置的 3 个真实录制 Run（熔断、机械错自愈、代码切片通关）：

```bash
uv run python scripts/build_demo_bundle.py
```

## 硬件文本网表差异审查（v1.2）

纯确定性插件，对两版标准化 CSV 或 KiCad 6/7 `.net`（S-expression）网表做逐引脚比对，不调用模型、不联网。CSV 输入列（表头大小写不敏感）为 `refdes,pin,net,part_number,package,net_class,voltage`，每行表示一条「器件引脚 → 网络」连接。

```bash
uv run python scripts/netlist_diff.py examples/netlist-diff/old.csv examples/netlist-diff/new.csv --format json
```

KiCad 网表按文件后缀（`.net` / `.kicad_net`）自动识别，也可用 `--input-format csv|kicad` 显式覆盖输入格式；`--format` 只控制输出（json/markdown）：

```bash
uv run python scripts/netlist_diff.py examples/netlist-diff/old.net examples/netlist-diff/new.net --format json
```

输出三类核心 finding：

- **电源轨冲突**：电源网络被改接、同名电源网络标称电压变化（hard）；
- **未连接引脚**：已连接引脚变为空/`NC`（hard），新版新增未连接引脚（warn）；
- **封装不兼容**：料号与封装同时变化（hard），仅封装变化（warn）。

另有新增/删除器件、引脚增删和信号网络变更等 info 级记录，便于完整审计。差异是数据而非脚本失败，发现差异时退出码仍为 0；输入非法或文件不可读时返回非零。

## Pin-to-Pin 参数库与硬校验（v1.2）

版本化参数库位于 [`services/rd_gate/seeds/pin_to_pin.json`](services/rd_gate/seeds/pin_to_pin.json)，含 `source`、`rev`、规范化料号键（大写、去首尾空格）以及独立的只读 `avl` 认可供应商与替代料状态快照（`vendors`、`alternates`）。每个料号记录 `part_number`、`manufacturer`、`package`、`pin_count`、`voltage_max_v`、`current_max_a`、`temp_min_c`/`temp_max_c`、`rohs`、`safety`，数值单位分别为 V/A/℃。

替代料逐项硬校验：封装不同、引脚数不同、耐压降低、温区未覆盖原范围、额定电流降低、RoHS 丢失、安规标志丢失均报 hard；料号不在库中时普通件报 warn、安规件报 hard。`smps_dvt_release` 的在线 executor 与离线 evals 使用同一判定路径，命中 hard 直接走现有快通道/FALLBACK，不新增状态机分支。

## 本地 MCP Server（v1.3，Resources + Tools）

`adapters/mcp/` 是独立薄适配层，Core/Platform 不依赖 MCP。安装可选依赖后通过 stdio 启动（不监听网络端口）：

```bash
uv sync --extra platform --extra mcp
uv run rd-gate-mcp
```

提供三个只读 Resource，内容全部来自版本化 seed：

- `rdgate://controlled-docs`：仅 `effective_status == "active"` 的受控文档元数据；
- `rdgate://npi-rules`：DVT 阈值与 Pin-to-Pin 规则元数据；
- `rdgate://avl`：认可供应商列表（`avl.vendors` / `avl.alternates` 及审批状态）与认可料号参数快照（`parts`）。

六个受控 Tool：

- `search_controlled_docs`、`lookup_errata_by_code`：只读检索；
- `verify_dvt_and_bom`：DVT/BOM/Pin-to-Pin 规则 + 三态门控，不调用模型；
- `harness_check`：scope 校验，只执行 TASK-SPEC 声明的 `gate_commands`；
- `harness_scout`：在仓库内生成 context pack；
- `harness_pack_review`：为已通过的运行生成 sandwich review pack。

安全边界：所有参数使用 Pydantic `extra="forbid"`，MCP 调用层还会在分发前按白名单校验原始 arguments，未知字段直接返回结构化 `invalid_arguments`（不会被 SDK 静默过滤）；不暴露 SQL、任意 URL、任意命令或任意写路径；仓库根默认为启动目录，可用 `RD_GATE_MCP_REPO_ROOT` 指定，`spec_path`/`repo_root`/输出目录必须位于根内并拒绝绝对越界与 `..`；run-state 与 review pack 路径解析后必须留在 `.harness/runs` 内，且 `base_commit` 必须是完整 40 位 SHA；工具异常以结构化错误返回并移除本机绝对路径，不崩溃 server。

信任边界：`harness_check` 会执行仓库内 TASK-SPEC 声明的 `gate_commands`（通过 shell），因此其前提是仓库内 spec 本身可信；MCP 调用参数不能传入任意命令。`harness_check` 与 Core CLI 共用公开的 [`spec_agent_harness.review.run_state.record_run`](src/spec_agent_harness/review/run_state.py) 记录 run state，保持 `.harness/runs/<task_id>/state.json` 格式一致，可供后续 `harness_pack_review` 使用。

SDK 版本与升级复核：`pyproject.toml` 锁定 `mcp>=2.3,<3`。`adapters/mcp/server.py` 中的 `_install_argument_guard` 通过 `server.call_tool` 与 `_tool_manager.get_tool(...)` 注入原始参数白名单和 `additionalProperties: false`（若 SDK 内部结构变化会打印 stderr 警告并非致命降级为签名校验）。升级 `mcp` 版本时须按以下步骤复核：
1. 运行协议级单测 `uv run pytest tests/unit/test_mcp_tools.py tests/unit/test_mcp_resources.py`，确认真实 `stdio_client` / `ClientSession` 下 `list_tools`、`list_resources`、`read_resource`、`call_tool` 均正常；
2. 确认所有工具 schema 仍保留 `additionalProperties: false`，且 `sql`、`command` 等未知参数通过真实 MCP 协议仍返回 `is_error=True` 与 `invalid_arguments`；
3. 确认 `_install_argument_guard` 失效降级测试仍输出 stderr 警告且不阻断 server 启动。

## 目录结构

```text
spec-agent-harness/
├── AGENTS.md                                 # 仓库协作与门禁说明
├── LICENSE                                   # MIT
├── README.md
├── pyproject.toml
├── .env.example                              # Platform 本地配置模板（.env 不入库）
├── docker-compose.yml                        # 本地 PostgreSQL 16 + pgvector
├── docs/
│   ├── specs/
│   │   ├── 00-constitution.md                # 项目宪章、路由分层、状态机与红线
│   │   ├── 01-independent-review.md          # 独立架构审核报告
│   │   ├── 02-roadmap-and-tasks.md           # Phase 1–3 切片路线
│   │   ├── 03-v04-console-and-stm32-demo.md  # v0.4 控制台与 STM32 案例规范
│   │   └── 04-v10-rd-gate-platform.md        # v1.0 Platform 服务层规范（Slice 13–17）
│   └── templates/
│       └── task-spec.template.md             # 机器可解析的 TASK-SPEC 模板
├── examples/stm32-smps-dvt/                  # STM32 开关电源 DVT 真实业务案例
├── scripts/
│   ├── build_demo_bundle.py                  # 真实运行并导出 demo_bundle.json
│   ├── dev_up.sh                             # 探测/启动本地 PG、迁移与种子
│   └── dev_down.sh                           # 停止 dev_up 启动的 Docker 数据库
├── adapters/mcp/                             # v1.3 独立 MCP 薄适配层（Resources，stdio）
├── services/rd_gate/                         # v1.0 Platform 服务层
│   ├── config.py                             # DSN 等环境配置
│   ├── db/                                   # 手写幂等迁移、schema.sql
│   └── seeds/                                # 版本化公开文档种子与 384 维哈希向量
├── src/spec_agent_harness/
│   ├── domain/                               # 纯领域模型（零 IO）：spec.py、state_machine.py
│   ├── gates/                                # scope_guard.py、runner.py
│   ├── scout/                                # context_pack.py
│   ├── review/                               # escalation.py、sandwich_pack.py、ui_export.py
│   └── cli/                                  # main.py
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fixtures/
└── web/                                      # 静态审计控制台（Vite + React + TS + Tailwind）
    ├── public/demo_bundle.json               # 由 build_demo_bundle.py 真实生成
    └── src/
```

## 开发与验收

```bash
uv sync --extra platform --extra mcp
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src services adapters
uv run pytest

# 前端（控制台）
cd web && npm ci && npx tsc --noEmit && npm run build
```

领域层红线：`src/spec_agent_harness/domain/` 必须保持零外部 IO（不读文件、不跑子进程、不读环境变量、不访问网络），所有磁盘与 Git 操作下沉到 `gates/`、`review/`、`cli/`。

## 隐私与安全边界

- 仓库与提交历史中不出现本机绝对路径、凭据与个人信息；
- `.harness/`、`.venv/`、`__pycache__/` 等一律不入库；
- 升级包与审查包在生成时自动脱敏本机路径，可安全交给外部模型。

## License

[MIT](LICENSE)
