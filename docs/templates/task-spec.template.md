---
task_id: "TASK-001"
title: "简短任务描述"
tier: 2                          # 1 | 2 | 3（Tier 1 同样必须冻结本 Spec，仅免人工签收与 Phase 4 强审）
base_commit: "0000000000000000000000000000000000000000"  # 开工前须在干净工作区冻结为 40 位完整 SHA
allowed_files:                   # Git Scope Guard 硬白名单（仓库相对 POSIX 路径，禁止触碰清单外文件）
  - "src/example/module.py"
  - "tests/unit/test_module.py"
forbidden_actions:               # 硬红线声明
  - "no_new_dependencies"
  - "no_public_signature_change"
  - "no_any_type_bypass"
gate_commands:                   # 确定性门禁命令（按顺序执行）
  - "uv run ruff check ."
  - "uv run ruff format --check ."
  - "uv run mypy --strict src"
  - "uv run pytest tests/unit/test_module.py"
max_mechanical_retries: 2        # 机械错误最大自愈次数（红线违规为 0 次，即刻熔断）
gate_timeout_seconds: 300        # 单条门禁命令默认超时（秒）
---

# TASK-SPEC: [TASK-001] 简短任务描述

## 1. Context & Fact-Check（事实核验前置）
- **基线环境确认**：Python `>=3.11`、工作区干净（`git status --porcelain` 为空）、`base_commit` 已解析为 40 位 SHA。
- **只读参考文件**：
  - `path/to/readonly_reference.py`（说明需参考哪些类型/常量）

## 2. Interface & Data Contract（接口契约与签名）
- **输入 / 输出 Schema**（精确到字段名与类型）：
  ```python
  # 在此给出精确的 Pydantic Model / Dataclass / 函数签名
  ```
- **系统不变量（Invariants）与异常契约**：
  - 明确什么输入必须抛出什么异常，禁止静默吞错。

## 3. Boilerplate Anchor（样板代码锚定）
- **风格参照文件**：`src/path/to/sample.py`
- **需遵循的局部惯例**：日志格式、错误包装方式、命名风格。

## 4. Execution Slices（原子化执行步骤）
1. 创建或更新契约与类型定义。
2. 编写确定性验收测试（Given-When-Then，覆盖正常路径与至少 2 个边界/异常路径）。
3. 实现核心领域逻辑（严格按契约填空）。
4. 运行全部 `gate_commands` 并确认零报错、零越界文件修改。

## 5. Acceptance & Escalation（验收标准与熔断条件）
- **通过条件**：所有 `gate_commands` 返回码为 0，且 `Scope Guard`（`git diff --name-only <base_commit>` ∪ `git ls-files --others --exclude-standard`）确认无 `allowed_files` 之外的改动。
- **熔断条件**：
  - 触碰 `allowed_files` 以外任何文件；
  - 机械错误重试超过 `max_mechanical_retries` 次；
  - 连续两次出现完全相同的归一化错误签名（`sha256[:16]`）。
