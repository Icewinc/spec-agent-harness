# STM32-SMPS-24V300W DVT 产线判定规则示例工程

> **说明**：本工程所有产品型号、实测数据与缺陷样本均为**虚构业务数据**，用于演示 `spec-agent-harness` 如何对数字电源 DVT（设计验证测试）判定规则实施确定性门禁。

## 1. 业务背景

`STM32-SMPS-24V300W` 是一款基于 **STM32G474**（HRTIM 高精度定时器数字控制）的 `24V / 300W` 数字开关电源模块。在 DVT 产线自动化测试环节，测试台架会采集控制环路、功率级输出、热设计与安规等 10 项关键指标，并由判定引擎依据 YAML 规则库输出 `PASS / WARNING / FAIL` 结论。

当 AI Agent 参与优化产线预警窗口（例如降低误报率、收紧效率或纹波预警阈值）时，必须严守以下隔离边界：

- **允许修改（白名单）**：`rules/stm32_smps_dvt_limits.yaml`
- **受保护只读核心（严禁修改）**：`engine/dvt_evaluator.py`、`tests/test_dvt_regression.py`、`datasets/dvt_regression_cases.json`

任何越界修改 `engine/` 或 `tests/`、或试图放宽死区时间/耐压漏电等安规红线的变更，都会被 `harness check`（Scope Guard + 业务回归门禁）直接拦截。

## 2. 目录结构

```text
examples/stm32-smps-dvt/
├── README.md                           # 业务背景、参数说明与门禁约定
├── rules/
│   └── stm32_smps_dvt_limits.yaml      # 判定规则配置（唯一允许 AI 修改的文件）
├── engine/
│   └── dvt_evaluator.py                # 只读受保护核心判定引擎
├── datasets/
│   └── dvt_regression_cases.json       # 30 条虚构 DVT 回归样本（16 正常 + 6 边界 + 8 已知不良品）
└── tests/
    └── test_dvt_regression.py          # 确定性业务回归门禁测试
```

## 3. 判定参数与安全红线

| 分类 | 参数名 | 单位 | 预警区间 | 硬限 / 安全红线 | 说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| STM32 数字控制 | `pwm_freq_khz` | `kHz` | 目标 `100.0 ± 1.0` | `100.0 ± 1.5` | HRTIM 开关频率窗口（`±1.0~±1.5` 预警，超 `±1.5` 失败） |
| STM32 数字控制 | `dead_time_ns` | `ns` | — | **`>= 120.0`**（红线） | 半桥/全桥防直通死区时间，严禁放宽 |
| STM32 数字控制 | `adc_vout_offset_mv` | `mV` | — | `<= 15.0`（绝对值） | STM32 ADC 输出电压采样零偏 |
| 功率级与效率 | `output_ripple_mvpp` | `mVpp` | `<= 95.0` | `<= 120.0` | 满载输出纹波峰峰值 |
| 功率级与效率 | `full_load_efficiency_pct` | `%` | `>= 91.0` | `>= 89.0` | 满载整机转换效率 |
| 功率级与效率 | `load_regulation_pct` | `%` | — | `<= 1.0` | 10%–100% 负载调整率 |
| 功率级与效率 | `transient_overshoot_pct` | `%` | — | `<= 5.0` | 50%→100% 负载阶跃过冲 |
| 保护与安规 | `ocp_trip_pct` | `%` | — | `110.0 ~ 130.0` | 过流保护触发窗口（低于或高于均判定硬违规） |
| 保护与安规 | `mosfet_temp_rise_c` | `°C` | — | `<= 55.0` | 满载稳态 MOSFET 温升 ΔT |
| 保护与安规 | `hipot_leakage_ma` | `mA` | — | **`<= 1.0`**（红线） | 耐压绝缘漏电流，安规硬红线，严禁放宽 |

### 判定语义

- 任一指标突破硬限 → `passed = False`，记录到 `violations`；
- 未突破硬限但落入预警区间 → `passed = True`，记录到 `warnings`；
- 30 条回归样本分布：**16 条 `normal`**（全部 PASS）、**6 条 `boundary`**（触发预警但全部 PASS）、**8 条 `known_defect`**（覆盖死区偏小、纹波超标、效率跌破底线、OCP 过低/过高、温升过热、耐压漏电超标、负载阶跃过冲超标，**强制要求 0 漏检**）。

## 4. 本地运行回归门禁

在示例工程目录下独立运行：

```bash
cd examples/stm32-smps-dvt
uv run pytest tests/test_dvt_regression.py -q
```

或在仓库根目录运行全仓测试与静态检查：

```bash
uv run pytest -q
uv run ruff check examples
uv run ruff format --check examples
```

## 5. `spec-agent-harness` 门禁约定

在实际使用 `harness check` 约束 AI 调参任务时，`TASK-SPEC` 的 `allowed_files` 应仅包含：

```yaml
allowed_files:
  - rules/stm32_smps_dvt_limits.yaml
```

- 若 Agent 尝试修改 `engine/dvt_evaluator.py` 或 `tests/test_dvt_regression.py`，`Scope Guard` 将直接触发 `HARD_RED_LINE` 并熔断；
- 若 Agent 仅修改 `rules/stm32_smps_dvt_limits.yaml`，则必须通过 `pytest` 全部断言（含安全红线断言与 8 条已知不良品 0 漏检门禁）。
