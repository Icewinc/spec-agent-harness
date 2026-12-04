# 00 - 项目宪章与核心规范（Constitution · v1.0 修订版）

> 本文档是 `spec-agent-harness` 的最高工程约束（Frozen Baseline）。所有开发切片、门禁脚本与 Agent 协作均须遵守本宪章；如需变更核心规则，须先评审确认后再修订本文档。
>
> **v1.0 宪章修订说明（2026-12-02）**：
> - 在完整保留 `v0.1–v0.4` 纯 Python 确定性内核（**Core 层**）不变的前提下，新增 **Platform 服务层（`services/rd_gate/`）**，用于承载可持久化运行、可上线的「开关电源与 ESP32 固件研发诊断与发版门禁平台」。
> - 原“全局零数据库、零 Web 框架”红线修订为：**Core 层继续严守零数据库、零 Web 框架；Platform 层允许使用 `FastAPI + PostgreSQL 16 (pgvector) + SSE`，但严禁反向污染 Core 层依赖。**

---

## 1. 项目定位与双层架构边界

- **Core 层（`src/spec_agent_harness/`，v0.1–v0.4 冻结基线）**：
  - 本地优先（Local-First）、CLI 驱动的 Spec-Driven 多模型协作门禁与状态机框架。
  - **强约束**：零数据库、零 Web 后端、零前端构建依赖；`domain/` 严禁任何外部 IO。
- **Platform 层（`services/rd_gate/` + `docker-compose.yml`，v1.0 演进主线）**：
  - 基于 Core 层确定性护栏落地的**开关电源与 ESP32 固件研发诊断与发版门禁服务**。
  - **强约束**：
    - 仅单向依赖 Core 层（`services/rd_gate` 可调用 `spec_agent_harness`，Core 层绝不导入 `services/rd_gate`）；
    - Platform 专属依赖（如 `fastapi`、`uvicorn`、`psycopg`/`sqlalchemy`、`pgvector`）必须放入 `pyproject.toml` 的独立可选依赖组 `[project.optional-dependencies] platform`，确保仅安装 Core CLI 时保持极简零重依赖。
- **前端层（`web/`，静态优先 + 可选连服务）**：
  - 保留纯静态离线演示与本地导入模式（保障 GitHub Pages 始终可用）；
  - v1.0 可选增加连接本地/线上 Platform API 的实时审核模式。

---

## 2. 技术基线与纯度边界

- **语言与工具链**：`Python >= 3.11`，使用 `uv` 管理虚拟环境、可编辑安装与依赖。
- **Core 层核心依赖（极简原则）**：
  - `pydantic >= 2.0`（Spec 与报告契约校验）
  - `pyyaml`（Frontmatter 解析）
  - `typer`（CLI 入口，命令名 `harness`）
- **Platform 层核心技术栈（可选依赖组 `platform`）**：
  - `FastAPI` + `uvicorn`（异步 API 与 SSE 流式推流）
  - `PostgreSQL 16` + `pgvector`（单一持久化底座：业务/文档/向量/任务事件流/Golden Dataset，支持 `Docker Compose` 一键拉起）
  - `ModelRouter` 必须内置确定性离线模式（`OFFLINE_DETERMINISTIC`），保证无外部付费 API Key 时本地单测与 CI 全绿。
- **静态门禁工具与默认配置**：
  - `ruff`（默认规则 `ruff check .` + 格式检查 `ruff format --check .`）
  - `mypy --strict` + `pydantic.mypy` 插件（配置在 `pyproject.toml`）
  - `pytest`（单元测试与集成测试；测试中临时 Git 仓库仅设置仓库级/命令级 `user.name` 与 `user.email`，严禁修改宿主全局 Git 配置）
  - 门禁子进程默认超时：`300` 秒（可在 Spec 中按需覆盖）
- **路径归一化规范**：所有参与对比和报告的路径统一归一化为**仓库相对 POSIX 路径**（使用 `/` 分隔，去除前导 `./` 与冗余斜杠，禁止绝对路径或 `..` 逃逸）。
- **架构分层与纯度红线**：
  - `domain/`（含 Core 与 Platform 各自的纯领域规则模块）**严禁包含任何外部 IO**（禁止文件读写、子进程调用、环境变量/网络/数据库访问）。
  - `gates/` 封装所有确定性外部命令执行（`git`、`ruff`、`mypy`、`pytest`），输出结构化 `GateResult`。
- **Platform 持久化与防幻觉铁律**：
  - **奥卡姆剃刀三阶梯（模型侧铁律）**：正则/哈希/SQL/AST 能确定性完成的绝不调用小模型；小模型能完成非结构化抽取的绝不调用强模型；所有数值比较、电气容差、状态机流转 100% 归纯 Python 代码。
  - **阻断式门禁定位**：Platform 严格定位于嵌入研发/NPI 流程的阻断式门禁（Gatekeeper），不做泛化研发知识库聊天问答。
  - **禁止自由 Text-to-SQL 与模型直写数据库**：所有数据查询必须通过参数化只读工具函数，所有业务写库只能由确定性状态机或人工审核端点执行。
  - **禁止主观浮点置信度门控**：不得依赖 LLM 自报的 `confidence` 浮点数或脆弱的 `logprobs` 决定放行；一律采用**确定性三态门控（`PASS` / `NEEDS_REVIEW` / `FALLBACK`）**。
  - **执行落库与 SSE 消费解耦**：任务执行按步持久化写入 PostgreSQL 事件表（支持 `idempotency_key` 幂等）；SSE 端点只订阅持久化事件流并支持 `Last-Event-ID` 断线续推，不因客户端断连中断后台任务。
- **开源卫生与隐私红线**：
  - 仓库源码、文档、测试固件、示例数据与导出包中严禁硬编码本机绝对路径或个人隐私信息。
  - 运行态产物与本地双端协作备忘统一放在 `.harness/`（如 `.harness/runs/`、`.harness/NOTES.md`），由 `.gitignore` 严格忽略，不进入 Git 历史。

---

## 3. 三档任务路由矩阵（Routing Matrix）

| 档位 | 执行策略 | 适用场景 | 强约束 |
| :--- | :--- | :--- | :--- |
| **Tier 1** | 廉价/本地执行模型单段执行 + 确定性门禁 | 单文件局部重构、纯函数补单测、按明确契约写 CRUD/类型补齐 | **同样必须生成带 `allowed_files` 和 `gate_commands` 的 `TASK-SPEC`** 以启用 Scope Guard 与门禁；可省略人工签收，门禁全绿后免 Phase 4 强审 Diff |
| **Tier 2** | 强模型规划出 Spec → 执行模型切片落地 → 硬门禁 → 强模型审 Diff | 跨 2–3 个文件的特性开发、带状态转移的业务逻辑、有样板可仿的模块 | 必须先人工/强模型冻结 `TASK-SPEC`；通过全部确定性门禁后方可进入 Phase 4 强审 Diff |
| **Tier 3** | 全程强模型（Planner / Coder） | 0-to-1 架构搭建、复杂并发/一致性设计、核心状态机建模、疑难故障根因排查（RCA） | 禁用廉价模型盲目试错，直接由强模型收敛，仍受确定性门禁约束 |

---

## 4. 四段式状态机与硬门禁（State Machine）

```text
[IDLE]
  │
  ▼
[PHASE_1_SCOUT] ── 事实核验失败（分支/基线/脏工作区/文件不符）──► [REJECTED]
  │ (产出 AST/签名级 Context Pack)
  ▼
[PHASE_2_SPEC] ── Tier 2/3 签收冻结（Tier 1 自动冻结）──► [SPEC_FROZEN]
  │ (要求工作区干净，并将 base_commit 解析锁定为 40 位完整 SHA)
  ▼
[PHASE_3_EXECUTE]
  │
  ├── 触碰硬红线（改范围外文件 / 擅自加依赖 / 破契约 / 同一错误签名连续 2 次）──► [FUSE_BLOWN]
  ├── 机械错误（Lint/格式/简单类型错）── 允许携带精准 stderr 最多自愈 2 次 ──► 超限转 [FUSE_BLOWN]
  │
  ▼ (全部确定性门禁通过：Scope Guard + Lint + Format + Type + Test)
[PHASE_4_REVIEW] ── (Tier 1 可跳过；Tier 2/3 强审 Diff 发现隐性破坏) ──► [FUSE_BLOWN]
  │
  ▼
[DONE]
```

### 关键硬门禁定义

1. **事实核验与基线冻结门禁（Fact-Check & Baseline Freeze）**：
   - 开工进入执行前，工作区**必须干净**（`git status --porcelain` 输出为空），否则直接拒绝开工，避免把历史脏改动误算进当前切片 diff。
   - `base_commit` 在冻结时必须解析并固化为 **40 位完整 commit SHA**（如 `git rev-parse HEAD`）。
2. **Git 范围锁门禁（Scope Guard）**：
   - 变更文件集合取以下两路的并集，并全部归一化为仓库相对 POSIX 路径：
     1. `git diff --name-only <base_commit>`（同时覆盖 `base_commit..HEAD` 的新增提交、暂存区 staged 与工作区 unstaged 已追踪改动）；
     2. `git ls-files --others --exclude-standard`（覆盖所有未追踪新文件，且自动尊重 `.gitignore`）。
   - 凡出现不在 `TaskSpec.allowed_files` 白名单内的路径，立即标记为 `ScopeViolation`（硬红线，0 次重试直接熔断）。
3. **红线项分阶段检查归属（Forbidden Actions Enforcement）**：
   - `no_any_type_bypass`：由 `mypy --strict` 机械检查兜底。
   - `no_new_dependencies`：由 Scope Guard 锁定 `pyproject.toml` / 锁文件不在 `allowed_files` 中间接兜底。
   - `no_public_signature_change`：v0.1–v0.4 阶段由 Phase 4 强审 Diff 兜底，已具备 AST 签名对比基础能力。
4. **分层熔断协议与错误签名归一化（Two-Tier Circuit Breaker & Error Signature）**：
   - **一击熔断（Hard Red-Line）**：修改 `allowed_files` 以外文件、破坏冻结接口、新增未授权依赖、或连续两次出现完全相同的归一化错误签名。
   - **有限自愈（Mechanical Retry）**：单纯的格式、未使用 import、简单类型标注错误，允许执行模型基于精准 `stderr` 最多重试 **2 次**；第 2 次仍失败则立即熔断。
   - **错误签名归一化规则（Error Signature）**：
     - 输入：`(command_id_or_name, exit_code, combined_truncated_output)`；
     - 归一化步骤：去除 ANSI 颜色/控制码 → 将仓库根目录及临时目录路径替换为 `<REPO>` → 剔除耗时与时间戳数字（如 `in 0.13s`、ISO 时间）→ 过滤空行与纯分隔线，取前 5 行有效诊断摘要行 → 计算 `sha256` 前 16 位十六进制串。
5. **标准熔断升级包（Escalation Packet）**：触发 `FUSE_BLOWN` 时，自动生成包含以下 4 项的紧凑 Markdown/JSON 现场包，供强模型直接接手：
   - 冻结的 `TASK-SPEC`；
   - `git diff <base_commit>`（含越界文件清单）；
   - 失败门禁的截断 `stderr` 与归一化错误签名；
   - 当前已尝试次数与状态轨迹。

---

## 5. 探索压缩与三明治审查规范

- **前置探索压缩（Scout & Compress）**：优先用确定性脚本（目录树 + Python AST 提取类/函数签名、docstring、常量与关联测试路径）生成高密度 Context Pack，并强制设置行数/Token 上限，禁止仅靠小模型自由发挥写散文摘要导致丢失精确签名。
- **后置三明治审查（Sandwich Review）**：提交给强模型审查时，不喂整个仓库源码，只喂 `Frozen Spec + 门禁通过摘要 + git diff <base_commit>`，让强模型聚焦检查：是否满足 Spec 验收条件、有无隐性边界破坏、有无硬编码与未捕获异常。
