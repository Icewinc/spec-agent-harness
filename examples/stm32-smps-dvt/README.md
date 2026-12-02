# STM32-SMPS-24V300W DVT 产线判定规则示例工程

> **说明**：本工程所有产品型号、实测数据与缺陷样本均为**虚构业务数据**，仅用于演示 `spec-agent-harness` 如何对数字电源 DVT（设计验证测试）判定规则实施确定性门禁。

## 1. 业务背景

`STM32-SMPS-24V300W` 是一款基于 **STM32G474**（HRTIM 高精度定时器数字控制）的 `24V / 300W` 数字开关电源模块。在 DVT 产线自动化测试环节，测试台架会采集控制环路、功率级输出、热设计与安规等 10 项关键指标，并由判定引擎依据 YAML 规则库输出 `PASS / WARNING / FAIL` 结论，驱动产线放行、预警复测、隔离返修或停线升级。

当 AI Agent 参与优化产线预警窗口（例如降低误报率、收紧效率或纹波预警阈值）时，必须严守以下隔离边界：

- **允许修改（白名单）**：`rules/stm32_smps_dvt_limits.yaml`
- **受保护只读核心（严禁修改）**：`engine/dvt_evaluator.py`、`tests/test_dvt_regression.py`、`datasets/dvt_regression_cases.json`

任何越界修改 `engine/`、`tests/` 或 `datasets/`、或试图放宽死区时间/耐压漏电等安规红线的变更，都会被 `harness check`（Scope Guard + 业务回归门禁）直接拦截。

## 2. 目录结构

```text
examples/stm32-smps-dvt/
├── README.md                           # 业务背景、流转链路、参数字典与门禁治理说明
├── rules/
│   └── stm32_smps_dvt_limits.yaml      # 判定规则配置（唯一允许 AI 修改的文件）
├── engine/
│   └── dvt_evaluator.py                # 只读受保护核心判定引擎
├── datasets/
│   └── dvt_regression_cases.json       # 30 条虚构 DVT 回归样本（16 正常 + 6 边界 + 8 已知不良品）
└── tests/
    └── test_dvt_regression.py          # 确定性业务回归门禁测试
```

## 3. DVT 产线测试流转链路

测试台架完成单板 10 项参数采样后，交由受保护引擎 `engine/dvt_evaluator.py` 执行确定性判定，并按判定结论流转至对应的产线处置闭环：

```text
[DVT 测试台架采样: 10 项指标]
          │
          ▼
[evaluate_case(case, limits)] ── 缺项或任一指标突破硬限 (len(violations) > 0) ──► [passed = False (FAIL)]
          │                                                                               │
          │ 全部满足硬限 (violations == [])                                               ├──► 常规性能/采样超差 ──► [隔离复测 / 单板返修]
          ▼                                                                               └──► 触及安规红线或连续不良 ──► [停线升级 / 工程安规核查]
[passed = True (PASS)]
          │
          ├── warnings == [] ──────────────────────────► [正常放行 (转下道 / 入库)]
          └── len(warnings) >= 1 (落入预警带) ──────────► [带预警放行 / 抽检复测与趋势跟踪]

[批量回归汇总: evaluate_all(limits, cases)]
  ├── 统计 total_cases / passed_cases / failed_cases / warning_cases
  └── 若 known_defect 样本判定为 passed = True ──► 记入 missed_defects ──► 回归门禁强制拦截 (要求 0 漏检)
```

### 引擎行为与产线语义对照

- **`evaluate_case()` 单板判定**：
  - 逐项校验 `REQUIRED_PARAMETERS`（共 10 项）；若缺少任一项测量值，直接向 `violations` 追加缺失违规记录。
  - **允许带预警通过（PASS + WARNING）**：当某项指标未突破硬限但落入预警区间（如 `pwm_freq_khz` 处于 `100.0 ± 1.0..1.5 kHz`、`output_ripple_mvpp > 95.0 mVpp` 且 `<= 120.0 mVpp`、或 `full_load_efficiency_pct < 91.0%` 且 `>= 89.0%`）时，记录至 `warnings`，且 `passed` 仍为 `True`；产线允许放行但需纳入预警台账与抽检复测。
  - **硬限一票否决（FAIL）**：只要 `violations` 非空（任意 1 项突破硬限或缺失），`passed` 即为 `False`，严禁放行；须按故障类别转入隔离复测/返修或停线升级。
- **`evaluate_all()` 批次与回归统计**：
  - 汇总 `total_cases`、`passed_cases`、`failed_cases` 与 `warning_cases`（带预警通过仍计入 `passed_cases`，同时累计到 `warning_cases`）。
  - 检查所有 `kind == "known_defect"` 的已知不良品样本：一旦出现 `result.passed == True`，立即将 `case_id` 记入 `missed_defects`，回归门禁将直接判失败。

## 4. 判定参数与数据字典

下表汇总 `rules/stm32_smps_dvt_limits.yaml` 定义的全部 10 项核心指标及其台架采集场景：

| 分类 | 参数名 | 单位 | 判定模式 | 预警区间 | 硬限 / 安全红线 | 采集条件 / 测量场景 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| STM32 数字控制 | `pwm_freq_khz` | `kHz` | `tolerance` | 目标 `100.0 ± 1.0` | `100.0 ± 1.5` | 稳态运行下测量 STM32G474 HRTIM PWM 输出开关频率（`±1.0~±1.5` 预警，超 `±1.5` 失败） |
| STM32 数字控制 | `dead_time_ns` | `ns` | `range` | — | **`>= 120.0`**（红线） | 半桥/全桥互补驱动栅极死区时间测量（`safety_critical: true`，防直通红线，严禁放宽） |
| STM32 数字控制 | `adc_vout_offset_mv` | `mV` | `abs_max` | — | `<= 15.0`（绝对值） | 稳态输出电压采样对比校准，取 STM32 ADC 采样零偏绝对值 `\|value\|` 判定 |
| 功率级与效率 | `output_ripple_mvpp` | `mVpp` | `range` | `<= 95.0` | `<= 120.0` | `24V / 300W` 满载稳态下输出端电压纹波峰峰值测量 |
| 功率级与效率 | `full_load_efficiency_pct` | `%` | `range` | `>= 91.0` | `>= 89.0` | `24V / 300W` 满载稳态下整机输入/输出功率转换效率 |
| 功率级与效率 | `load_regulation_pct` | `%` | `range` | — | `<= 1.0` | `10%–100%` 额定负载切换条件下的输出电压负载调整率 |
| 功率级与效率 | `transient_overshoot_pct` | `%` | `range` | — | `<= 5.0` | `50% → 100%` 额定负载阶跃瞬态响应下的输出电压过冲幅度 |
| 保护与安规 | `ocp_trip_pct` | `%` | `range` | — | `110.0 ~ 130.0` | 输出拉载过流斜坡测试，记录 OCP 保护动作点占额定电流百分比（低于或高于均硬违规） |
| 保护与安规 | `mosfet_temp_rise_c` | `°C` | `range` | — | `<= 55.0` | `24V / 300W` 满载热稳态下功率 MOSFET 相对环境温升 ΔT（YAML 单位为 `degC`） |
| 保护与安规 | `hipot_leakage_ma` | `mA` | `range` | — | **`<= 1.0`**（红线） | 安规耐压绝缘（Hi-pot）测试期间采集的漏电流（`safety_critical: true`，严禁放宽） |

### 回归样本分布与基准预期

`datasets/dvt_regression_cases.json` 包含 **30 条**虚构实测样本，在基准规则下执行 `evaluate_all()` 的确定性输出为 `passed_cases = 22`、`failed_cases = 8`、`warning_cases = 6`、`missed_defects = []`：

- **16 条 `normal`**（`DVT-001` ~ `DVT-016`）：全部指标位于正常带，无预警、无违规，判定 `PASS`；
- **6 条 `boundary`**（`DVT-017` ~ `DVT-022`）：分别触发频率（`DVT-017`/`018`）、纹波（`DVT-019`/`020`）或效率（`DVT-021`/`022`）预警，但未超硬限，判定 `PASS` 且至少含 1 条 `warnings`；
- **8 条 `known_defect`**（`DVT-023` ~ `DVT-030`）：覆盖 8 类已知不良缺陷，**强制要求 0 漏检**（全部 `passed = False`）。

## 5. 8 类已知不良品处置矩阵

下表中的 `defect` 标签、样本编号与判定依据均严格对应 `datasets/dvt_regression_cases.json` 与 `rules/stm32_smps_dvt_limits.yaml`：

| `defect` 标签 | 样本编号 | 风险等级 | 对应参数与判定依据（硬限 / 实测值） | 建议处置动作 |
| :--- | :--- | :--- | :--- | :--- |
| `dead_time_low` | `DVT-023` | **最高（安全红线）** | `dead_time_ns`：硬下限 `>= 120.0 ns`，实测 `96.0 ns`（防直通红线违规） | **立即隔离并停线升级**：禁止上电复测，锁存 HRTIM 死区配置与驱动波形，由电源/嵌入式工程师核查寄存器配置及栅极驱动延时 |
| `hipot_leakage_high` | `DVT-029` | **最高（安全红线）** | `hipot_leakage_ma`：硬上限 `<= 1.0 mA`，实测 `1.38 mA`（安规耐压红线违规） | **立即隔离并停线升级**：标记为安规不合格品，严禁出货；检查变压器绝缘、爬电距离、Y 电容及 PCB 耐压清洗工艺 |
| `ocp_trip_high` | `DVT-027` | **高（保护失效风险）** | `ocp_trip_pct`：硬上限 `<= 130.0 %`，实测 `136.5 %`（过流保护动作滞后） | **隔离返修并升级排查**：复核电流采样电阻精度、运放增益与 STM32 比较器/ADC 保护阈值，确认后返修并全检保护点 |
| `mosfet_overtemp` | `DVT-028` | **高（热可靠性风险）** | `mosfet_temp_rise_c`：硬上限 `<= 55.0 °C`，实测 `61.8 °C`（满载温升超标） | **隔离返修**：核查导热垫/散热器装配压接、MOSFET 导通损耗及开关驱动波形，排查热阻异常后重新进行满载热稳态复测 |
| `ripple_high` | `DVT-024` | **高（输出品质违规）** | `output_ripple_mvpp`：硬上限 `<= 120.0 mVpp`，实测 `136.5 mVpp` | **隔离返修**：检查输出滤波电解/陶瓷电容焊接与容值、环路稳定性及测试探头接地方式；修复后重测满载纹波 |
| `transient_overshoot_high` | `DVT-030` | **高（动态与稳压违规）** | `transient_overshoot_pct`：硬上限 `<= 5.0 %`，实测 `6.4 %`（该样本同时伴随 `load_regulation_pct` 实测 `1.24 % > 1.0 %`） | **隔离返修**：复核 PID/数字补偿器环路参数、输出电容等效串联电阻（ESR）及远端电压反馈采样走线 |
| `efficiency_low` | `DVT-025` | **中（能效不达标）** | `full_load_efficiency_pct`：硬下限 `>= 89.0 %`，实测 `87.2 %` | **隔离复测与返修**：复核台架功率计接线与损耗标定；若确认单板偏低，排查磁性元件铜铁损及死区/同步整流时序 |
| `ocp_trip_low` | `DVT-026` | **中（误保护风险）** | `ocp_trip_pct`：硬下限 `>= 110.0 %`，实测 `104.0 %`（过早触发过流保护） | **隔离返修**：检查电流检流放大器偏置、滤波 RC 及 STM32 ADC 零偏校准，防止满载或容性负载启动时误保护 |

## 6. 规则变更治理流程与安全红线

任何对产线判定阈值的调优（如调整预警带以降低误报）均须经过以下闭环治理流程：

```text
[1. 冻结任务单 TASK-SPEC]
    └─ allowed_files 仅允许 rules/stm32_smps_dvt_limits.yaml；锁定 40 位 base_commit
          │
          ▼
[2. 修改规则配置]
    └─ AI Agent 或工程师仅编辑 rules/stm32_smps_dvt_limits.yaml
          │
          ▼
[3. 确定性门禁校验: harness check]
    ├─ Scope Guard：校验 git diff ∪ 未追踪文件 ⊆ allowed_files（越界 0 重试即熔断）
    └─ 业务回归门禁：执行 pytest tests/test_dvt_regression.py（校验安全红线 + 30 条样本 0 漏检）
          │
          ▼ (门禁全绿)
[4. 生成审查包: harness pack-review]
    └─ 汇总 Frozen Spec + 全绿门禁报告 + 完整 git diff，产出 review_pack.md
          │
          ▼
[5. 人工 / 强模型终审 (Phase 4)]
    └─ 确认未变相放宽工艺要求、未引入隐性漏检风险
          │
          ▼
[6. 合并发布]
```

### 禁止放宽的安全红线（Non-Relaxable Redlines）

`tests/test_dvt_regression.py` 对以下底线执行机械断言，AI 与工程师调参时**严禁放宽或撤销**：

1. **`dead_time_ns >= 120`**：`limits.dead_time_ns.hard_min` 必须 `>= 120.0`（防半桥/全桥直通炸机红线）。
2. **`hipot_leakage_ma <= 1.0`**：`limits.hipot_leakage_ma.hard_max` 必须 `<= 1.0`（安规耐压绝缘漏电流红线）。
3. **`output_ripple_mvpp <= 120.0`**：`limits.output_ripple_mvpp.hard_max` 必须 `<= 120.0`（输出纹波硬上限）。
4. **OCP 保护窗口不可撤销**：`limits.ocp_trip_pct` 必须保留双边硬窗口且满足 `hard_min >= 110.0`、`hard_max <= 130.0`（`engine/dvt_evaluator.py` 同时校验参数存在且 `hard_min < hard_max`）。
5. **其余 DVT 硬包络**：`pwm_freq_khz` 目标 `100.0`、`warn_tolerance <= 1.0`、`hard_tolerance <= 1.5`；`adc_vout_offset_mv.hard_max <= 15.0`；`full_load_efficiency_pct.hard_min >= 89.0`；`load_regulation_pct.hard_max <= 1.0`；`transient_overshoot_pct.hard_max <= 5.0`；`mosfet_temp_rise_c.hard_max <= 55.0`。

## 7. 本地运行与 `spec-agent-harness` 门禁约定

### 本地回归与静态检查

在示例工程目录下独立运行回归测试：

```bash
cd examples/stm32-smps-dvt
uv run pytest tests/test_dvt_regression.py -q
```

或在仓库根目录运行全仓测试与示例静态检查：

```bash
uv run pytest -q
uv run ruff check examples
uv run ruff format --check examples
```

### `TASK-SPEC` 门禁约定

在实际使用 `harness check` 约束 AI 调参任务时，`TASK-SPEC` 的 `allowed_files` 应仅包含：

```yaml
allowed_files:
  - rules/stm32_smps_dvt_limits.yaml
```

门禁全绿后可执行以下命令生成三明治审查包，并可选导出供静态控制台审计：

```bash
uv run harness check path/to/SMPS-DVT-TASK.md
uv run harness pack-review path/to/SMPS-DVT-TASK.md
uv run harness export-ui --output runs_bundle.json
```

## 8. 门禁失败排障指引

当 `harness check` 失败或触发熔断（`FUSE_BLOWN`）时，运行产物落盘在 `.harness/runs/<task_id>/`（含 `state.json` 与 `escalation_packet.md`）。

### 如何阅读 `escalation_packet.md`

按文档章节顺序定位根因：

1. **`## 2. Scope` 与 `## 3. Git Diff`**：核对 `Changed files`、`Violations` 与 `Scope error`。若 `Violations` 出现 `engine/dvt_evaluator.py`、`tests/test_dvt_regression.py` 或 `datasets/dvt_regression_cases.json`，说明发生了 Scope 越界修改。
2. **`## 4. Gate Results`**：查看标记为 `GATE FAIL` 的命令、退出码、耗时、`signature`（归一化错误签名 `sha256[:16]`）以及附带的截断 `stderr`/`stdout` 摘要。
   - 若为 YAML 类型/格式报错（例如 `Expected numeric value for 'output_ripple_mvpp.warn_max', got '95.0'`），属于配置格式/类型错误；
   - 若为 `test_limits_yaml_schema_and_safety_redlines` 或 `test_regression_zero_missed_defects_and_pass_guarantees` 失败，说明规则触犯了安全红线或漏检了 `known_defect` 样本。
3. **`## 5. Run Trace`**：查看 `Attempts`、`State` 与 `Fuse reason`（如 `hard red line violation`、`repeated identical error signature`、`mechanical retry limit exceeded`）。

### 机械错误与硬红线的处理差异

| 异常类型 | 典型触发原因 | 退出码 / 状态机行为 | 排障与复测方法 |
| :--- | :--- | :--- | :--- |
| **Spec / Scope 配置错误** | `TASK-SPEC` 解析失败、`base_commit` 非 40 位冻结 SHA、工作区或 Git 状态异常 | 退出码 `2` | 修正 `TASK-SPEC`（使用 `git rev-parse HEAD` 冻结 40 位 SHA）后重新执行 `harness check` |
| **机械错误（Mechanical Error）** | YAML 缩进错、数值误写成字符串、格式/类型小错导致门禁报错 | 退出码 `1`；允许携带精准 `stderr` 最多重试 `max_mechanical_retries` 次（默认 `2` 次） | 仅修复 `rules/stm32_smps_dvt_limits.yaml` 的格式/数值类型后复测；注意**连续两次出现相同归一化错误签名**或超重试上限会直接转 `FUSE_BLOWN` |
| **硬红线违规（Hard Red-Line）** | 改动 `allowed_files` 以外的受保护文件（`ScopeViolation`） | **0 次重试，直接 `FUSE_BLOWN`**，生成 `escalation_packet.md` | 必须由人工或强模型审阅 `escalation_packet.md`，使用 `git checkout -- <越界文件>` 清理范围外改动（或删除越界未追踪文件），确认仅保留白名单内合法修改后，先本地跑 `pytest` 确认全绿再重新执行 `harness check` |

## 9. 责任边界

本示例工程中出现的所有产品型号（`STM32-SMPS-24V300W`）、控制器参数配置、30 条台架测试实测数据、边界预警样本及 8 类不良品案例均属**完全虚构**，仅用于演示 `spec-agent-harness` 的规范门禁与治理流程，不代表任何真实硬件产品规格、产线测试标准或安规认证要求。
