# 02 - 分阶段演进路线与原子开发切片（Roadmap & Tasks）

> 本文档面向执行 Agent 按切片串行推进。所有切片均按 **45–60 分钟可完成、可独立单测验收** 的粒度拆解。每次开发只推进 **1 个切片**，完成后跑通全量验收命令、核对 `git status` 无越界并独立提交 1 个 commit，再进入下一切片。
>
> **自举节奏（Dogfooding）**：Slice 01–04 期间由主控 Agent 通过 `git status` / `git diff` 人工把关越界；Slice 04 完成后，从 **Slice 05 起直接用 `harness check` 门禁自身开发**。

---

## Phase 1（v0.1）：Spec 解析 + Git 范围锁 + 确定性门禁 MVP

**阶段目标**：不接任何大模型 API，先把“确定性护栏”做实——只要给它一份 `TASK-SPEC` Markdown 文件，就能自动校验契约格式、检查 Git 工作区是否越界、依次跑完门禁命令，并输出结构化验收报告。

### Slice 01：Git 初始化、开源卫生基线与工具链骨架
- **目标**：
  - 先创建 `.gitignore`（确保忽略 `.harness/`、`.venv/`、`__pycache__/`、`.mypy_cache/`、`.pytest_cache/`、`.ruff_cache/`、`*.egg-info/`、`.DS_Store`）与开源 `LICENSE`（MIT）；
  - 执行 `git init`，并在仓库级配置干净的提交作者信息（如 GitHub `noreply` 邮箱，不暴露本机主机名），完成 `README.md`、`LICENSE`、`.gitignore` 与 `docs/` 规范文档的首次基线 commit（确认 `.harness/` 未被追踪）；
  - 配置 `pyproject.toml`（`Python >=3.11`、`uv` 可编辑安装、`typer`、`pydantic>=2.0`、`pyyaml`、dev 依赖 `ruff`/`mypy`/`pytest`、`mypy` 启用 `strict = true` 与 `pydantic.mypy` 插件、注册 CLI 入口 `harness = "spec_agent_harness.cli.main:app"`）；
  - 搭好分层子包目录与最小冒烟测试。
- **可变动范围**：
  - `.gitignore`
  - `LICENSE`
  - `pyproject.toml`
  - `uv.lock`
  - `src/spec_agent_harness/__init__.py`
  - `src/spec_agent_harness/domain/__init__.py`
  - `src/spec_agent_harness/gates/__init__.py`
  - `src/spec_agent_harness/scout/__init__.py`
  - `src/spec_agent_harness/review/__init__.py`
  - `src/spec_agent_harness/cli/__init__.py`
  - `src/spec_agent_harness/cli/main.py`（最小可运行 `typer` 占位入口）
  - `tests/__init__.py`
  - `tests/unit/__init__.py`
  - `tests/integration/__init__.py`
  - `tests/unit/test_smoke.py`
- **验收标准**：`uv run ruff check . && uv run ruff format --check . && uv run mypy --strict src && uv run pytest` 全绿，且 `git status` 确认 `.harness/` 处于忽略状态。

### Slice 02：Spec 契约模型与纯函数解析器（`domain/spec.py`）
- **目标**：
  - 用 Pydantic v2 定义 `TaskSpec`（解析 YAML Frontmatter：`task_id`、`title`、`tier`、`base_commit`、`allowed_files`、`forbidden_actions`、`gate_commands`、`max_mechanical_retries`、`gate_timeout_seconds` 默认 300）；
  - 严格遵守 `domain/` 零外部 IO 红线：只暴露纯函数 `parse_task_spec(raw_markdown: str) -> TaskSpec`（磁盘读文件留给 Slice 04 的 CLI 层）；
  - 对 `allowed_files` 执行仓库相对 POSIX 路径归一化校验（拒绝绝对路径与 `..` 逃逸），对缺必填项、非法 `tier`、空 `allowed_files`、畸形 YAML 抛出清晰校验异常。
- **可变动范围**：
  - `src/spec_agent_harness/domain/spec.py`
  - `tests/unit/test_spec.py`
- **验收标准**：至少 6 个单元测试（合法 Spec、缺失必填项、非法 tier、畸形 YAML、空白名单、路径归一化与 `..`/绝对路径拦截），全量门禁全绿。

### Slice 03：Git 范围锁门禁（`gates/scope_guard.py`）
- **目标**：
  - 实现干净工作区校验与 `base_commit` 40 位 SHA 解析检查；
  - 变更集合取两路并集：`git diff --name-only <base_commit>` ∪ `git ls-files --others --exclude-standard`，全部归一化为仓库相对 POSIX 路径后与 `TaskSpec.allowed_files` 做差集；
  - 差集非空即返回 `ScopeViolation`（硬红线阻断）。
- **可变动范围**：
  - `src/spec_agent_harness/gates/scope_guard.py`
  - `tests/unit/test_scope_guard.py`
  - `tests/integration/test_scope_guard_git.py`
- **验收标准**：在 `tmp_path` 临时 Git 仓库（仅设仓库级 `user.name`/`email`，不动全局配置）中验证：范围内修改通过、范围外已追踪修改阻断、已暂存/已提交越界改动阻断、未追踪新文件阻断、`.gitignore` 文件放行、路径归一化防绕过。

### Slice 04：确定性门禁执行器与 CLI 入口（`gates/runner.py` + `cli/main.py`）
- **目标**：
  - 实现门禁命令串行执行器（默认超时 300 秒），捕获 `exit_code`、截断 `stderr/stdout`、耗时，并按宪章规则计算归一化错误签名（去 ANSI → 路径替换 `<REPO>` → 去耗时/时间戳 → 前 5 行有效错误 → `sha256[:16]`），汇总输出 `GateReport`；
  - 在 `cli/main.py` 完成磁盘读取 `.md` 与 `harness check <spec.md>` 命令，串起 `Spec 解析 → Scope Guard → Gate Commands`，输出清晰 PASS/FAIL 报告，失败返回非零退出码。
- **可变动范围**：
  - `src/spec_agent_harness/gates/runner.py`
  - `src/spec_agent_harness/cli/main.py`
  - `tests/fixtures/valid_spec.md`
  - `tests/fixtures/invalid_scope_spec.md`
  - `tests/unit/test_runner.py`
  - `tests/integration/test_cli_check.py`
- **验收标准**：
  - 基于 `tests/fixtures/` + 临时 Git 仓库完成端到端 PASS/FAIL 与退出码验收；
  - 对 `docs/templates/task-spec.template.md` 仅验证可正常解析并渲染结构化报告、不崩溃（不要求在该模板上跑出 PASS）；
  - 全量门禁全绿。

---

## Phase 2（v0.2）：四段式状态机 + 分层熔断 + 升级包生成

**阶段目标**：把单次检查升级为有状态的任务执行追踪，支持“机械错误最多自愈 2 次、红线违规 1 次即熔断”，并在熔断时自动生成给强模型的标准诊断现场包。

### Slice 05：纯领域状态机与分层熔断规则（`domain/state_machine.py`）
- **目标**：实现 `IDLE → PHASE_1_SCOUT → PHASE_2_SPEC → SPEC_FROZEN → PHASE_3_EXECUTE → PHASE_4_REVIEW → DONE / REJECTED / FUSE_BLOWN` 状态转移与分层熔断判定（`domain/` 保持零外部 IO；明确支持 Tier 1 自动冻结与跳过 Phase 4 强审）。
- **可变动范围**：
  - `src/spec_agent_harness/domain/state_machine.py`
  - `tests/unit/test_state_machine.py`
- **验收标准**：覆盖所有合法转移、非法跳转拒绝、Tier 1 跳过人工签收与 Phase 4、机械错误第 1/2 次重试放行与第 3 次熔断、连续 2 次相同错误签名即刻熔断、硬红线 0 次重试即刻熔断。

### Slice 06：本地运行态落盘与 Escalation Packet 生成（`review/escalation.py`）
- **目标**：在 `.harness/runs/<task_id>/state.json` 记录每次执行轨迹与冻结的 40 位 `base_commit`；触发 `FUSE_BLOWN` 时，自动生成紧凑 Markdown 升级包（`escalation_packet.md`：Spec + `git diff <base_commit>` + 截断 `stderr` + 归一化错误签名 + 门禁报告），并在 CLI 暴露 `harness escalate` / 自动落盘钩子。
- **可变动范围**：
  - `src/spec_agent_harness/review/escalation.py`
  - `src/spec_agent_harness/cli/main.py`
  - `tests/unit/test_escalation.py`
  - `tests/integration/test_run_state_and_escalation.py`
- **验收标准**：模拟一次 Scope 越界与一次单测连败，验证状态落盘与升级包生成正确、无本机绝对路径硬编码、可直接复制给强模型接手。

---

## Phase 3（v0.3）：AST 探索压缩 + 签名门禁 + 三明治 Diff 审查包

**阶段目标**：补齐“探索压缩（Scout & Compress）”与“强审 Diff（Sandwich Review）”两端的自动化打包，并补齐 `no_public_signature_change` 机械门禁。

### Slice 07：AST/签名级 Context Pack 提取器与公共签名对比（`scout/context_pack.py`）
- **目标**：给定目标目录或文件列表，用 Python `ast` 提取目录树、类/函数公共签名、类型注解、docstring 与对应测试路径，按行数/字符上限裁剪输出 `context_pack.md`；顺手提供基于 AST 的公共签名对比函数，为 `no_public_signature_change` 提供机械检查能力；CLI 暴露 `harness scout <paths>`。
- **可变动范围**：
  - `src/spec_agent_harness/scout/context_pack.py`
  - `src/spec_agent_harness/cli/main.py`
  - `tests/unit/test_context_pack.py`
- **验收标准**：能对本仓库自身 `src/` 生成紧凑且不丢签名的 `context_pack.md`，并能检出测试固件中对公共函数签名的破坏性修改。

### Slice 08：三明治审查包生成器（`review/sandwich_pack.py`）
- **目标**：在 `PHASE_4_REVIEW` 阶段，自动汇总 `Frozen Spec + 全绿 GateReport + git diff <base_commit>`，生成 `review_pack.md`（CLI 命令 `harness pack-review <spec.md>`），直接喂给强模型做最终架构与隐性风险验收。
- **可变动范围**：
  - `src/spec_agent_harness/review/sandwich_pack.py`
  - `src/spec_agent_harness/cli/main.py`
  - `tests/unit/test_sandwich_pack.py`
  - `tests/integration/test_cli_pack_review.py`
- **验收标准**：在临时 Git 仓库中模拟完整切片通过后一键产出 `review_pack.md`，且全仓库 `ruff`、`mypy --strict`、`pytest` 全绿。
