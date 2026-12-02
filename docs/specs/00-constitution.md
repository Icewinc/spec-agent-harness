# 00 - 项目宪章与核心规范（Constitution）

> 本文档是 `spec-agent-harness` 的最高工程约束（Frozen Baseline）。所有开发切片、门禁脚本与 Agent 协作均须遵守本宪章；如需变更核心规则，须先评审确认后再修订本文档。

---

## 1. 项目定位与范围边界

- **核心定位**：本地优先（Local-First）、CLI 驱动的 Spec-Driven 多模型协作门禁与状态机框架。
- **聚焦范围**：只承接工程方法论落地（探索压缩、三档路由、四段式状态机、高精度执行 Spec、确定性门禁、熔断升级、三明治 Diff 审查）。
- **明确不做（v0.1–v0.2 非目标）**：
  - 不内置 Web 后端（FastAPI）、ORM 或重型数据库（统一采用本地文件系统 + JSON/YAML 状态持久化）。
  - 不强绑定特定模型厂商或外部编排框架（保持纯 Python 核心解耦，未来通过独立适配器按需接入）。
  - 保持单切片轻量聚焦（每个原子开发切片控制在约 45–60 分钟可独立验收的粒度）。

---

## 2. 技术基线与纯度边界

- **语言与工具链**：`Python >= 3.11`，使用 `uv` 管理虚拟环境、可编辑安装与依赖。
- **核心依赖（极简原则）**：
  - `pydantic >= 2.0`（Spec 与报告契约校验）
  - `pyyaml`（Frontmatter 解析）
  - `typer`（CLI 入口，命令名 `harness`）
- **静态门禁工具与默认配置**：
  - `ruff`（默认规则 `ruff check .` + 格式检查 `ruff format --check .`）
  - `mypy --strict` + `pydantic.mypy` 插件（配置在 `pyproject.toml`）
  - `pytest`（单元测试与集成测试；测试中临时 Git 仓库仅设置仓库级/命令级 `user.name` 与 `user.email`，严禁修改宿主全局 Git 配置）
  - 门禁子进程默认超时：`300` 秒（可在 Spec 中按需覆盖）
- **路径归一化规范**：所有参与对比和报告的路径统一归一化为**仓库相对 POSIX 路径**（使用 `/` 分隔，去除前导 `./` 与冗余斜杠，禁止绝对路径或 `..` 逃逸）。
- **架构分层与纯度红线**：
  - `domain/` **严禁包含任何外部 IO**（禁止文件读写、子进程调用、环境变量/网络访问）。例如 `domain/spec.py` 只暴露纯函数 `parse_task_spec(raw_markdown: str) -> TaskSpec`；磁盘文件读取统一放在 `cli/`（或外围 loader）层。
  - `gates/` 封装所有确定性外部命令执行（`git`、`ruff`、`mypy`、`pytest`），输出结构化 `GateResult`。
- **开源卫生与隐私红线**：
  - 仓库源码、文档、测试固件与升级包输出中严禁硬编码本机绝对路径或个人隐私信息。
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
   - `no_public_signature_change`：v0.1–v0.2 阶段由 Phase 4 强审 Diff 兜底；Phase 3（Slice 07 AST 签名提取器落地后）升级为机械 AST 公共签名对比门禁。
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
