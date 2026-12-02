# spec-agent-harness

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

### 产物布局

```text
.harness/runs/<task_id>/
├── state.json              # 状态机、每次 Attempt 的门禁结果与归一化错误签名
├── escalation_packet.md    # 熔断时自动生成
└── review_pack.md          # pack-review 生成
```

`.harness/` 已被 `.gitignore` 忽略，不会进入版本库；所有打包文本在写出前都会做本机路径替换（`<REPO>` / `<HOME>`）与 ANSI 清理。

## 熔断规则

| 情形 | 处理 |
| --- | --- |
| 触碰 `allowed_files` 之外的文件 | 硬红线，0 次重试，立即 `FUSE_BLOWN` |
| 连续 2 次出现完全相同的归一化错误签名 | 立即 `FUSE_BLOWN` |
| 机械错误（格式/类型/测试失败） | 按 `max_mechanical_retries` 自愈，默认 2 次 |
| 重试次数超限 | `FUSE_BLOWN` 并生成 Escalation Packet |
| Tier 1 执行通过 | 直接 `DONE`，跳过 Phase 4 强审 |
| Tier 2/3 执行通过 | 进入 `PHASE_4_REVIEW`，可生成 Sandwich Review Pack |

## 目录结构

```text
spec-agent-harness/
├── AGENTS.md                                 # 仓库协作与门禁说明
├── LICENSE                                   # MIT
├── README.md
├── pyproject.toml
├── docs/
│   ├── specs/
│   │   ├── 00-constitution.md                # 项目宪章、路由分层、状态机与红线
│   │   ├── 01-independent-review.md          # 独立架构审核报告
│   │   ├── 02-roadmap-and-tasks.md           # Phase 1–3 切片路线
│   │   └── 03-v04-console-and-stm32-demo.md  # v0.4 控制台与 STM32 案例规范
│   └── templates/
│       └── task-spec.template.md             # 机器可解析的 TASK-SPEC 模板
├── src/spec_agent_harness/
│   ├── domain/                               # 纯领域模型（零 IO）：spec.py、state_machine.py
│   ├── gates/                                # scope_guard.py、runner.py
│   ├── scout/                                # context_pack.py
│   ├── review/                               # escalation.py、sandwich_pack.py
│   └── cli/                                  # main.py
└── tests/
    ├── unit/
    ├── integration/
    └── fixtures/
```

## 开发与验收

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict src
uv run pytest
```

领域层红线：`src/spec_agent_harness/domain/` 必须保持零外部 IO（不读文件、不跑子进程、不读环境变量、不访问网络），所有磁盘与 Git 操作下沉到 `gates/`、`review/`、`cli/`。

## 隐私与安全边界

- 仓库与提交历史中不出现本机绝对路径、凭据与个人信息；
- `.harness/`、`.venv/`、`__pycache__/` 等一律不入库；
- 升级包与审查包在生成时自动脱敏本机路径，可安全交给外部模型。

## License

[MIT](LICENSE)
