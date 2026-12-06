# 05 - 架构演进脉络、底层原理与 v1.1–v1.3 扩展路线图

> 本文档用于沉淀 `spec-agent-harness` 在 SDD（Spec-Driven Development）推进过程中的**规划演变依据、底层工程原理、工业/车规级工程映射、红队反模式教训与 v1.0 之后的扩展路线**。
>
> **核心原则**：表层实现必须克制、可验证、可展示（先交付跑通的 `v1.0.0` 确定性底座）；同时把背后的模型边界、工具/MCP 协议设计与业务第一性原理理清并落盘，确保每次迭代都有据可依、换任何 Agent 也能延续同一条技术脉络。

---

## 一、SDD 规划演进脉络（厚通用底座 + 薄业务适配层）

| 阶段 | 核心交付 | 关键转折与演进依据 |
| :--- | :--- | :--- |
| **v0.1–v0.3（Core 内核）** | 纯 Python CLI：`Spec` 契约、Git 范围锁、门禁执行器、四段式状态机、分层熔断、AST 压缩、三明治审查包 | 解决“多模型协作改代码失控”的元问题——把口头 Prompt 约束变成确定性机械护栏。 |
| **v0.4（静态审计台 + STM32 示例）** | `harness export-ui` + React/TS/Tailwind 静态控制台（GitHub Pages）+ `examples/stm32-smps-dvt/` 真实案例 | 解决“纯 CLI 看不见摸不着”的展示短板；用真实命令跑出的零假数据案例，建立可点开、可本地导入的审计面。 |
| **v1.0（Core + Platform 双层隔离）** | 同仓新增 `services/rd_gate/`：PG16 + `pgvector`、版本隔离双语 RRF 检索、ESP32 串口 Panic 解析、开关电源 DVT + 非标脏 BOM 容差硬校验、异步落库 + SSE 断线续播、离线对抗评测 | 放弃“另起炉灶”与“车间注塑/泛化聊天”伪需求，直接复用 Core 护栏切入电子研发与 NPI 试产两个真实咽喉节点，做到**自洽、持久化运行、可上线、贴业务痛点**。 |
| **v1.1（AI 引擎点火）** | 可插拔本地真实 Embedding + 近似参数红队用例、脏 BOM 轻量模型 Structured Output 与有界 Tool-Calling、真实 LLM 三维指标对抗评测 | 在已封板的确定性底座插槽上接入真实语义检索与真实大模型推理，用实测对比数据量化护栏收益。 |
| **v1.2–v1.3（冻结扩展区）** | `v1.2` 业务插件包（文本网表差异审查 / Pin-to-Pin 替代料合规）→ `v1.3` 标准 MCP Server 薄适配层（Resources + Tools） | 严守奥卡姆剃刀：按独立插件与协议适配层逐步外扩，绝不倒灌污染核心库。 |

---

## 二、穿透表层实现：4 条核心底层原理

### 1. 模型侧原理：奥卡姆剃刀三阶梯
不同能力的算子必须各司其职，用最低成本、最高确定性的手段解决对应层的问题：
1. **第一阶梯（纯确定性代码：正则 / 哈希 / SQL / AST）**：日志结构化切分、版本号硬过滤、电气参数与安全阈值比较、BOM 料号集合比对、状态机流转。**凡是代码能确定算出来的，绝不交给模型。**
2. **第二阶梯（轻量/快速模型：受限非结构化抽取）**：仅在输入格式高度脏乱（如客户非标 Excel/CSV 备注里的 MPN、封装、耐压值混排）或需要做意图初筛时介入，输出必须经过 Pydantic JSON Schema 与枚举强校验（失败重试 1 次仍错即熔断转 `FALLBACK`）。
3. **第三阶梯（强推理模型：跨文档归因与报告综合）**：仅在未命中快通道且已拿到版本隔离原文切片后介入，用于综合多份 Errata/Datasheet 线索起草 8D 归因建议，且结论必须受制于硬规则网关与物理页码锚点校验。

### 2. 检索与防坍塌原理：混合检索 + 元数据硬预过滤
- 电子元器件与硬件报错对字面极度敏感（如 `100nF` vs `100uF`、`0402` vs `0603`、商规 `0℃–70℃` vs 车规 `-40℃–125℃`、`EXCCAUSE: 0x1d`），纯 Dense Embedding 极易发生语义高维坍塌。
- 因此检索层坚持 **Metadata 硬预过滤（组件/版本/生效态以父表为准）→ 精确关键词/术语扩展 + 语义向量 → RRF 融合（带噪声阈值过滤）→ 强制物理页码锚点**，绝不裸跑纯向量。

### 3. 产品与交互原理：从“泛 RAG 问答”转向“阻断式发版门禁”
- 硬件与嵌入式工程师对黑盒聊天机器人的信任度极低（一次幻觉可能意味着整批 PCB 返工或烧板）。
- 因此本平台彻底放弃“通用研发问答机器人”形态，定位于**嵌入研发/NPI 流水线的阻断式门禁（Gatekeeper）**：平时静默执行，触碰红线或缺失物理页码出处时强行阻断并产出可审计的证据链，高风险节点强制走人工复核（HITL）并回流 Golden Dataset。

### 4. 工具侧与 MCP 协议设计原理（面向未来的解耦基建）
- **参数化只读工具契约与网关校验**：严禁向模型暴露自由 Text-to-SQL 或写库能力；所有数据访问收敛为强类型、带版本隔离参数的只读函数，并在模型调用与执行之间保留参数校验网关。
- **核心逻辑与协议传输解耦**：Core 层的 `harness` 门禁与 Platform 层的只读工具集全部写为纯 Python 服务函数，**零 MCP 协议导入**；进入 `v1.3` 时只需在薄适配层暴露标准 MCP Resources 与 Tools，即可无缝对接外部编码 Agent 与本地多模型路由。

---

## 三、工业与车规级工程原则映射（为什么底座具备跨行业复用性）

本仓库不盲目硬写车间的毫秒级视觉 AOI 或 PLC 实时控制代码，但其通用确定性底座在工程治理思想上与工业/车规标准高度同构：

| 工业 / 车规工程原则 | 本仓库 `v1.0.0` 对应的真实确定性实现 |
| :--- | :--- |
| **ISO 26262 故障安全（Fail-Safe）与防呆（Poka-Yoke）** | 确定性三态门控：输入残缺、缺页码引用、模型降级或触红线一律 **`FALLBACK` 保守阻断**，绝不默认放行 |
| **IATF 16949 变更控制与全生命周期追溯（Audit Trail）** | 冻结 40 位 `base_commit` SHA + 不可变 `job_events` + `review_decisions` 严禁覆写原始机器判定 + 受控文档版本隔离 |
| **ASPICE 过程严谨性（需求可跟踪、先规范后验证）** | SDD 规范驱动开发 + `TASK-SPEC` 契约 + `harness check` 阻断式门禁 + 线上线下共享 `assess_inputs()` 对抗评测 |
| **车间物理隔离与全内网离线约束** | Local-First + `OFFLINE_DETERMINISTIC` 零外网模式 + 本地 Docker / 本机 PG 一键私有化运行 |

---

## 四、红队反模式与明确不做清单（Non-Goals）

以下 4 类方向已在红队演练中证伪，**明确列入长期 Non-Goals**，防止后续迭代发生范围膨胀：
1. **跨企业/委外代工厂质量扯皮与扣款系统**：本质是商业博弈与法务推诿，缺乏透明数据通道，纯技术系统无解。
2. **泛化研发知识库聊天机器人**：搜索即弃、幻觉代价高、工程师更信原厂 Datasheet 原文。
3. **让 LLM 充当主控状态机或数学/电气参数核算器**：浮点数与阈值比较必须 100% 归确定性代码。
4. **重型图像波形/AOI 视觉识别、原生专有 EDA 二进制解析、微秒级 PLC 硬实时控制**：硬件闭环留给 MCU/DSP/PLC，本平台只消费结构化实测数值、标准文本日志与开源文本格式。

---

## 五、v1.1–v1.3 后续扩展路线（冻结在 v1.0.0 交付之后）

> **执行纪律**：以下扩展严格冻结在 `v1.0.0` 正式打标上线之后，按需逐版串行启动。

### v1.1 — AI 引擎点火版（Slice 18–20，在现成插槽上接入真实 AI 能力）
- **Slice 18（真实本地 Embedding 插槽 + 近似参数红队用例）**：在 `retrieval/embedding.py` 抽象 `Embedder` 协议，CI 默认保留零依赖 `HashEmbedder`，本地通过环境变量切换至私有本地 Embedding 模型（零出网）；评测集补充“字面近似但电气冲突”（如 `100nF` vs `100uF`、商规 `0℃–70℃` 冒充车规 `-40℃–125℃`）红队用例，量化对比哈希与真实 Embedding 召回表现。
- **Slice 19（脏 BOM LLM 结构化抽取 + 有界 Tool-Calling）**：正则快通道优先，正则无法解析的自然语言备注路由至轻量模型做 Pydantic Structured Output（失败 1 次转 `FALLBACK`）；在 `SYNTHESIZE` 阶段支持有界只读工具调用（上限 3 步，全步骤入参校验并写 `job_events`）。
- **Slice 20（真实 LLM 三维指标对抗评测报告）**：接入真实模型运行全部对抗用例，输出三维确定性指标——**Field-level Accuracy（字段抽取准确率）**、**Provenance Faithfulness（页码溯源忠实度）**、**Rule Gate Pass Rate（硬规则 100% 阻断率）**——形成裸模型 Baseline vs Guardrail 的真实实测对比表并写入 `README.md`。

### v1.2 — 业务插件包扩展（研发 → NPI 试产深化，已落地：Slice 21–23）
- **硬件文本网表差异审查插件（AllSpice 范式）**：面向 KiCad 6/7 `.net` 或标准化导出 CSV 网表，纯 Python 确定性集合比对两版网表，高亮电源轨冲突、未连接引脚与封装不兼容。**已落地**：`plugins/netlist_diff/`、`scripts/netlist_diff.py`。
- **NPI 跨品牌 Pin-to-Pin 替代料合规引擎**：在 Slice 15 脏 BOM 校验基础上扩展结构化元器件参数库，执行封装兼容、耐压/温标/额定电流下界与 RoHS/安规硬校验；并在 seed 中附带只读 `avl` 供应商/替代料状态快照（由 `services/rd_gate/seeds/pin_to_pin.py` 做引用一致性校验）。**已落地**：`domain/pin_to_pin.py`、版本化 `seeds/pin_to_pin.json`，并接入 executor/evals。

### v1.3 — 标准 MCP Server 薄适配与多模型路由生态（已落地：Slice 24–25，Slice 27 收口）
- **MCP Resources（只读上下文注入）**：暴露受控文档有效版本目录、NPI 规则与 AVL 认可供应商/替代料及参数只读快照。**已落地**：`adapters/mcp/resources.py`（`rdgate://controlled-docs`、`rdgate://npi-rules`、`rdgate://avl`）。
- **MCP Tools（原子化受控操作）**：在独立 `adapters/mcp/` 薄层封装 `search_controlled_docs`、`lookup_errata_by_code`、`verify_dvt_and_bom` 与 Core 的 `harness check / scout / pack-review`，与 CLI 共用公开的 `spec_agent_harness.review.run_state.record_run`；锁定 `mcp>=2.3,<3`，本地 stdio 运行、数据不出域，具备 stdio 协议级未知字段拦截与降级测试，同时保证 Core 与 Platform 核心包始终保持零 MCP 耦合。**已落地**：`adapters/mcp/tools.py`、`adapters/mcp/server.py`。

**尚未落地（明确后续）**：远程/SSE MCP transport、鉴权与多租户；真实供应商 AVL 在线抓取；KiCad 原理图/PCB 二进制解析；复杂封装兼容矩阵；MCP 依赖仍不进入 Core/Platform。
