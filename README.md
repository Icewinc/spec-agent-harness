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

## 目录规划

```text
spec-agent-harness/
├── README.md                                 # 项目总览与使用方式
├── docs/
│   ├── specs/
│   │   ├── 00-constitution.md                # 项目宪章、三档路由、四段式状态机与红线规范
│   │   ├── 01-independent-review.md          # 独立架构审核报告（原方案盲区与修正决策）
│   │   └── 02-roadmap-and-tasks.md           # 分阶段演进路线与 45–60 分钟原子开发切片
│   └── templates/
│       └── task-spec.template.md             # 机器可解析的高精度 TASK-SPEC 模板
├── src/spec_agent_harness/                   # （待本地 Agent 按切片实现）
│   ├── domain/                               # 纯领域模型：Spec Schema、状态机、熔断规则（零外部 IO）
│   ├── gates/                                # 确定性门禁：Git 范围锁、静态检查、测试运行器
│   ├── scout/                                # 上下文侦察与 AST/签名级压缩打包
│   ├── review/                               # 熔断升级包与 Sandwich Diff 审查包生成
│   └── cli/                                  # 本地 CLI 入口
└── tests/                                    # （待本地 Agent 按切片实现）
    ├── unit/
    └── integration/
```

## 给本地 Agent 的启动方式

本项目采用 **SDD（Spec-Driven Development）** 推进方式：
1. 先通读 `docs/specs/00-constitution.md`（红线与技术基线）和 `docs/specs/01-independent-review.md`（关键架构修正）。
2. 按 `docs/specs/02-roadmap-and-tasks.md` 中的切片顺序（从 `Slice 01` 开始），**每次只做一个切片**。
3. 每个切片动工前先核对前置依赖与可变动文件清单，完成后跑通对应验收命令并通过 Diff 审查，再进入下一切片。
