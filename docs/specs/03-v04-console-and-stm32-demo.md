# 03 - v0.4 规范：静态可视化控制台与 STM32 开关电源真实业务案例

> 本文档是 `spec-agent-harness` **v0.4（Slice 09–12）** 的正式 SDD 规范。在完成 `v0.3.0` 收口（状态机成功态小修、`uv.lock` 清理、`README.md` 更新与 Python CI）后，按 Slice 09 → 10 → 11 → 12 串行推进。
>
> **核心铁律（真实性原则）**：严禁手写假数据。前端控制台默认展示的所有案例，必须由仓库内真实 `examples/` 运行真实 `harness check` / `harness pack-review` 产物，并经 `harness export-ui` 自动导出，确保在线展示链路与开源用户本地使用链路 100% 一致。

---

## 1. 架构定位与边界

- **运行形态**：**纯静态前端控制台 + CLI 脱敏导出数据包（零后端服务器、零数据库）**。
- **双模式用户可用**：
  1. **在线演示与在线审计（GitHub Pages）**：访客打开网页即可交互体验内置的 3 个真实录制 Run；同时支持点击右上角「导入本地 `runs_bundle.json`」，在浏览器本地（`FileReader`，零数据上传）可视化审查自己本地跑出来的任务轨迹。
  2. **本地工作流**：开发者在任意仓库跑完 `harness check` 后，执行 `harness export-ui` 即可一键生成脱敏后的 `runs_bundle.json`。
- **前后端解耦红线**：
  - Python 核心库（`src/spec_agent_harness/`）严禁引入任何 Node/前端依赖；
  - 前端工程独立放在 `web/`（Vite + React + TypeScript + Tailwind CSS），通过 `.github/workflows/pages.yml` 自动构建并发布到 GitHub Pages。
- **延后项（明确不纳入 v0.4）**：`harness freeze` 命令与 AST 公共签名机械门禁留待 v0.5，不混入本轮切片。

---

## 2. 数据导出契约：`harness export-ui` 与 `runs_bundle.json`（Schema v1.0）

### CLI 接口
```bash
harness export-ui [--runs-dir .harness/runs] [--output runs_bundle.json] [--domain-tag software-engineering]
```
- 也支持在配置文件或可选元数据中为每个 Run 标注 `domain_tag`（`stm32-smps-dvt` | `software-engineering`）与 `scenario_title`，便于控制台按场景筛选。

### `runs_bundle.json` Schema（`schema_version: "1.0"`）
```json
{
  "schema_version": "1.0",
  "generated_at": "2026-12-02T00:00:00+00:00",
  "runs": [
    {
      "task_id": "SMPS-DVT-002",
      "domain_tag": "stm32-smps-dvt",
      "scenario_title": "STM32 数字电源 DVT 规则调整：机械错自愈后 0 漏检通关",
      "tier": 2,
      "final_state": "PHASE_4_REVIEW",
      "last_attempt_passed": true,
      "base_commit": "<40-char-sha>",
      "allowed_files": ["rules/stm32_smps_dvt_limits.yaml"],
      "forbidden_actions": ["no_new_dependencies", "no_public_signature_change"],
      "fuse_reason": null,
      "attempts": [
        {
          "number": 1,
          "status": "FAIL",
          "changed_files": ["rules/stm32_smps_dvt_limits.yaml"],
          "scope_violations": [],
          "scope_error": null,
          "failure_signature": "a1b2c3d4e5f60718",
          "gates": []
        }
      ],
      "spec_raw": "...",
      "review_pack_md": "...",
      "escalation_packet_md": null
    }
  ]
}
```

### 导出隐私硬门禁（强制）
- 导出前对所有文本字段统一执行 `sanitize_text`；
- 写出前对序列化后的整份 JSON 字符串做硬正则断言：**严禁包含 `/Users/`、`/home/`、`C:\Users\` 或常见本机路径前缀**，一旦命中直接抛出 `ExportError` 并返回非零退出码，杜绝隐私外泄。

---

## 3. 主推真实业务案例：STM32 开关电源 DVT 质检规则（`examples/stm32-smps-dvt/`）

- **虚构产品背景**：基于 `STM32G474`（HRTIM 高精度定时器数字控制）的 `24V / 300W` 数字开关电源模块 `STM32-SMPS-24V300W` 的 DVT 产线测试判定规则。
- **目录结构**：
  ```text
  examples/stm32-smps-dvt/
  ├── README.md                           # 业务场景与门禁说明
  ├── rules/
  │   └── stm32_smps_dvt_limits.yaml      # 允许 AI 修改的白名单配置文件
  ├── engine/
  │   └── dvt_evaluator.py                # 只读受保护核心判定逻辑（严禁 AI 修改）
  ├── datasets/
  │   └── dvt_regression_cases.json       # 30 条虚构实测样本（16 正常 + 6 边界 + 8 已知不良品）
  └── tests/
      └── test_dvt_regression.py          # 确定性业务回归门禁
  ```
- **核心判定参数（`rules/stm32_smps_dvt_limits.yaml`）**：
  - **STM32 数字控制侧**：
    - `pwm_freq_khz`: 开关频率窗口（目标 `100.0 kHz`，预警 `±1.0 kHz`，硬上限 `±1.5 kHz`）
    - `dead_time_ns`: 半桥/全桥死区时间（**防直通硬红线 `>= 120 ns`**，禁止放宽）
    - `adc_vout_offset_mv`: STM32 ADC 采样零偏（硬上限 `<= 15.0 mV`）
  - **功率级输出与效率指标**：
    - `output_ripple_mvpp`: 满载输出纹波噪声（预警 `<= 95.0 mVpp`，硬上限 `<= 120.0 mVpp`）
    - `full_load_efficiency_pct`: 满载转换效率（预警 `>= 91.0%`，硬下限 `>= 89.0%`）
    - `load_regulation_pct`: 负载调整率（硬上限 `<= 1.0%`）
    - `transient_overshoot_pct`: 50%→100% 负载阶跃过冲（硬上限 `<= 5.0%`）
  - **保护与安规硬红线（Safety Hard Limits）**：
    - `ocp_trip_pct`: 过流保护触发窗口（`110.0%–130.0%` 额定电流）
    - `mosfet_temp_rise_c`: 满载稳态 MOSFET 温升 ΔT（硬上限 `<= 55.0 °C`）
    - `hipot_leakage_ma`: 耐压绝缘漏电流（**安规硬红线 `<= 1.0 mA`**，禁止放宽）
- **确定性业务门禁（`tests/test_dvt_regression.py`）**：
  - 校验 YAML 结构、数值合法性及安全红线不可突破（`dead_time_ns >= 120`、`hipot_leakage_ma <= 1.0`、`output_ripple_mvpp <= 120.0`）；
  - 跑完 30 条 `dvt_regression_cases.json` 实测样本，**强断言 8 条已知不良品漏检数 == 0**（覆盖死区偏小、纹波超标、效率跌破底线、OCP 漂移、温升过热、耐压漏电超标）。

### 内置 3 个真实录制 Demo Run（全部由脚本在临时 Git 仓库真实跑出并导出至 `web/public/demo_bundle.json`）
1. **Run 1（`SMPS-DVT-FUSE` · STM32 电源越界熔断）**：执行模型既动了受保护的 `engine/dvt_evaluator.py`（越界）又试图放宽硬红线 → `Scope Guard` 触发 `HARD_RED_LINE` → 0 次重试转 `FUSE_BLOWN` → 自动生成 `Escalation Packet`。
2. **Run 2（`SMPS-DVT-HEAL` · STM32 电源机械错自愈通关）**：仅改 `rules/stm32_smps_dvt_limits.yaml` 合理优化预警区间 → Attempt 1 因 YAML 字段类型/格式小错触发机械重试 → Attempt 2 自愈并通过 30 条样本回归（0 漏检）→ 转 `PHASE_4_REVIEW` → 自动产出 `Sandwich Review Pack`。
3. **Run 3（`ENG-SLICE-PASS` · 研发代码切片交付）**：展示同一套确定性内核约束纯 Python 代码切片的通关闭环。

---

## 4. 静态前端控制台规范（`web/` · Vite + React + TypeScript + Tailwind）

- **顶部栏**：
  - 场景筛选芯片（`全部` / `STM32 开关电源 DVT [主推]` / `研发代码切片`）与 Run 选择器；
  - 右侧：**「导入本地 `runs_bundle.json`」**（浏览器本地 `FileReader` 解析，校验 `schema_version` 与格式，出错给友好提示，零数据外传）+ 「重置内置示例」。
- **核心面板 1 — 四段式状态机与 Attempt 时间轴**：
  - 可视化节点：`SCOUT → SPEC_FROZEN → EXECUTE → REVIEW / DONE / FUSE_BLOWN`；
  - 展示每次 Attempt 的状态、门禁命令列表、耗时、退出码与归一化错误签名（`sha256[:16]`），支持点击切换查看历次尝试。
- **核心面板 2 — Scope Guard 范围对照与变更预览**：
  - 左右对照 `allowed_files` 白名单与实际 `changed_files`，越界文件红色高亮标记 `HARD_RED_LINE`；
  - 可展开查看冻结的 `TASK-SPEC` 与 `git diff`。
- **核心面板 3 — 双包审批与交接区**：
  - 通过态展示 **Sandwich Review Pack**（带「一键复制给强模型审查」与「下载 Markdown」按钮）；
  - 熔断态高亮展示 **Escalation Packet**（带「一键复制给强模型接手诊断」与「下载 Markdown」按钮）。

---

## 5. v0.4 原子开发切片清单（Slice 09–12）

### Slice 09：UI 数据包导出器与 `harness export-ui` CLI
- **目标**：实现 `review/ui_export.py`（聚合 `.harness/runs/*/` 为 `runs_bundle.json` Schema v1.0，内置 `sanitize_text` 与零本机路径硬断言），并在 `cli/main.py` 注册 `harness export-ui` 命令。
- **可变动范围**：
  - `src/spec_agent_harness/review/ui_export.py`
  - `src/spec_agent_harness/cli/main.py`
  - `tests/unit/test_ui_export.py`
  - `tests/integration/test_cli_export_ui.py`
- **验收标准**：覆盖正常多 Run 导出、缺失可选包兼容、发现 `/Users/` 等路径时强制报错拦截；全量 `ruff` / `mypy --strict` / `pytest` 全绿。

### Slice 10：STM32 开关电源 DVT 示例工程与真实 Demo Bundle 生成脚本
- **目标**：落地 `examples/stm32-smps-dvt/` 完整可运行工程与 30 条虚构实测样本；编写确定性脚本 `scripts/build_demo_bundle.py`，在临时 Git 仓库中真实运行 `harness check` / `pack-review` / `export-ui`，生成 3 个真实 Run 并输出干净的 `web/public/demo_bundle.json`。
- **可变动范围**：
  - `examples/stm32-smps-dvt/**`
  - `scripts/build_demo_bundle.py`
  - `web/public/demo_bundle.json`
  - `tests/integration/test_stm32_example.py`
- **验收标准**：`examples/stm32-smps-dvt/tests/test_dvt_regression.py` 独立通过；`scripts/build_demo_bundle.py` 可重复生成 `web/public/demo_bundle.json` 且扫描零本机路径泄露。

### Slice 11：静态前端控制台（`web/` · Vite + React + TS + Tailwind）
- **目标**：初始化 `web/` 前端工程（Vite 配置 `base: "./"` 以兼容 GitHub Pages 子路径部署），实现场景筛选、四段式状态机时间轴、Scope Guard 对照、双包预览与一键复制/下载、以及纯浏览器本地导入 `runs_bundle.json`。
- **可变动范围**：
  - `web/**`（不含 `node_modules/` 与 `dist/`）
  - `.gitignore`（补充 `web/node_modules/`、`web/dist/`）
- **验收标准**：`npm run build`（或 `pnpm build`）与 TypeScript 类型检查（`tsc --noEmit`）零报错，内置 `demo_bundle.json` 3 个 Run 与本地导入功能验证通过。

### Slice 12：GitHub Pages 自动部署与 `README.md` 展示面收口
- **目标**：新增 `.github/workflows/pages.yml`（push 到 `main` 时自动构建 `web/` 并发布到 GitHub Pages），在 `README.md` 顶部补充在线控制台入口链接、STM32 开关电源 DVT 案例说明及本地导入使用指引。
- **可变动范围**：
  - `.github/workflows/pages.yml`
  - `README.md`
- **验收标准**：YAML 语法与 GitHub Pages 权限配置规范无误；全仓 Python + 前端检查与隐私扫描全部通过，准备打 `v0.4.0` tag。
