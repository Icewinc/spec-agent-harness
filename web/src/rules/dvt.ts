export type GateDecision = "PASS" | "NEEDS_REVIEW" | "FALLBACK";
export type Severity = "ok" | "warn" | "hard";

export interface DvtMetricSpec {
  key: keyof DvtMeasurements;
  label: string;
  unit: string;
  step: number;
  rangeHint: string;
  safetyCritical?: boolean;
  riskWhenFailed: string;
}

export interface DvtMeasurements {
  pwm_freq_khz: number;
  dead_time_ns: number;
  adc_vout_offset_mv: number;
  output_ripple_mvpp: number;
  full_load_efficiency_pct: number;
  load_regulation_pct: number;
  transient_overshoot_pct: number;
  ocp_trip_pct: number;
  mosfet_temp_rise_c: number;
  hipot_leakage_ma: number;
}

export interface DvtCheckItem {
  key: keyof DvtMeasurements;
  label: string;
  value: number;
  unit: string;
  severity: Severity;
  summary: string;
  risk: string;
}

export interface BomFinding {
  ruleId: string;
  severity: "warn" | "hard";
  message: string;
}

export interface OfficialCitation {
  docId: string;
  revVersion: string;
  pageNum: number;
  sectionRef: string;
  excerpt: string;
  sourceUrl: string;
}

export interface DvtEvaluationResult {
  decision: GateDecision;
  headline: string;
  nextAction: string;
  items: DvtCheckItem[];
  bomFindings: BomFinding[];
  citations: OfficialCitation[];
}

export interface DvtPreset {
  id: string;
  label: string;
  tone: "ok" | "warn" | "danger";
  measurements: DvtMeasurements;
  bomNote: string;
  releaseAction: boolean;
}

// Thresholds mirror services/rd_gate/seeds/dvt_limits.json (STM32-SMPS-24V300W-DVT-1.0).
export const DVT_LIMITS = {
  pwm_freq_khz: { target: 100.0, warnTolerance: 1.0, hardTolerance: 1.5 },
  dead_time_ns: { hardMin: 120.0 },
  adc_vout_offset_mv: { hardMax: 15.0 },
  output_ripple_mvpp: { warnMax: 95.0, hardMax: 120.0 },
  full_load_efficiency_pct: { warnMin: 91.0, hardMin: 89.0 },
  load_regulation_pct: { hardMax: 1.0 },
  transient_overshoot_pct: { hardMax: 5.0 },
  ocp_trip_pct: { hardMin: 110.0, hardMax: 130.0 },
  mosfet_temp_rise_c: { hardMax: 55.0 },
  hipot_leakage_ma: { hardMax: 1.0 },
} as const;

export const DVT_METRICS: DvtMetricSpec[] = [
  {
    key: "dead_time_ns",
    label: "死区时间",
    unit: "ns",
    step: 5,
    rangeHint: ">= 120 ns（防炸管红线）",
    safetyCritical: true,
    riskWhenFailed: "死区过短会导致上下功率管同时导通直通短路，瞬间烧毁开关管。",
  },
  {
    key: "hipot_leakage_ma",
    label: "耐压绝缘漏电流",
    unit: "mA",
    step: 0.1,
    rangeHint: "<= 1.0 mA（安规红线）",
    safetyCritical: true,
    riskWhenFailed: "漏电流超标说明高低压绝缘失效，存在触电风险且无法通过安规认证。",
  },
  {
    key: "output_ripple_mvpp",
    label: "满载输出纹波",
    unit: "mVpp",
    step: 1,
    rangeHint: "<= 95 正常 / <= 120 上限",
    riskWhenFailed: "纹波毛刺过大会干扰后级芯片正常工作甚至引起误复位。",
  },
  {
    key: "full_load_efficiency_pct",
    label: "满载转换效率",
    unit: "%",
    step: 0.2,
    rangeHint: ">= 91% 正常 / >= 89% 下限",
    riskWhenFailed: "效率过低意味着大量电能变成热量，整机温升恶化、寿命缩短。",
  },
  {
    key: "mosfet_temp_rise_c",
    label: "功率管温升 ΔT",
    unit: "°C",
    step: 1,
    rangeHint: "<= 55 °C",
    riskWhenFailed: "温升过高会引发导通电阻增大与热失控，严重时烧穿器件。",
  },
  {
    key: "pwm_freq_khz",
    label: "开关频率",
    unit: "kHz",
    step: 0.1,
    rangeHint: "100.0 ± 1.0（硬限 ±1.5）",
    riskWhenFailed: "频率漂移超差会影响磁性元件工作点并恶化 EMI 辐射。",
  },
  {
    key: "ocp_trip_pct",
    label: "过流保护触发点",
    unit: "% 额定电流",
    step: 1,
    rangeHint: "110% ~ 130%",
    riskWhenFailed: "过低会在开机浪涌时误保护，过高则在短路故障时无法及时断电。",
  },
  {
    key: "transient_overshoot_pct",
    label: "动态负载过冲",
    unit: "%",
    step: 0.2,
    rangeHint: "<= 5.0%",
    riskWhenFailed: "负载突跳时电压过冲过高可能直接打坏后级低压芯片。",
  },
  {
    key: "load_regulation_pct",
    label: "负载调整率",
    unit: "%",
    step: 0.1,
    rangeHint: "<= 1.0%",
    riskWhenFailed: "轻载切重载时输出电压跌落严重，带载稳定性不达标。",
  },
  {
    key: "adc_vout_offset_mv",
    label: "ADC 采样零偏",
    unit: "mV",
    step: 0.5,
    rangeHint: "<= 15.0 mV",
    riskWhenFailed: "采样零偏过大会让闭环控制基准跑偏，导致输出电压失准。",
  },
];

const LM5146_CITATIONS: OfficialCitation[] = [
  {
    docId: "lm5146-datasheet-rev-a",
    revVersion: "Rev A",
    pageNum: 1,
    sectionRef: "1 Features",
    excerpt: "14-ns adaptive dead-time control; 0.8-V reference with ±1% feedback accuracy.",
    sourceUrl: "https://www.ti.com/lit/ds/symlink/lm5146.pdf",
  },
  {
    docId: "lm5146-datasheet-rev-a",
    revVersion: "Rev A",
    pageNum: 6,
    sectionRef: "7.1 Absolute Maximum Ratings",
    excerpt: "Input voltage VIN: –0.3 V (min) to 100 V (max).",
    sourceUrl: "https://www.ti.com/lit/ds/symlink/lm5146.pdf",
  },
];

export const DVT_PRESETS: DvtPreset[] = [
  {
    id: "pass",
    label: "正常品通过",
    tone: "ok",
    measurements: {
      pwm_freq_khz: 100.1,
      dead_time_ns: 150,
      adc_vout_offset_mv: 4.5,
      output_ripple_mvpp: 72,
      full_load_efficiency_pct: 92.4,
      load_regulation_pct: 0.4,
      transient_overshoot_pct: 2.8,
      ocp_trip_pct: 120,
      mosfet_temp_rise_c: 42,
      hipot_leakage_ma: 0.3,
    },
    bomNote: "本次无换料，全部维持原设计物料。",
    releaseAction: false,
  },
  {
    id: "warn",
    label: "纹波与效率边界预警",
    tone: "warn",
    measurements: {
      pwm_freq_khz: 101.2,
      dead_time_ns: 135,
      adc_vout_offset_mv: 8.0,
      output_ripple_mvpp: 108,
      full_load_efficiency_pct: 90.2,
      load_regulation_pct: 0.7,
      transient_overshoot_pct: 3.9,
      ocp_trip_pct: 122,
      mosfet_temp_rise_c: 51,
      hipot_leakage_ma: 0.5,
    },
    bomNote: "关键件 Q1 功率管拟替换为备选清单外的国产型号 MOSFET-ALT01。",
    releaseAction: true,
  },
  {
    id: "deadtime",
    label: "死区炸管红线拦截",
    tone: "danger",
    measurements: {
      pwm_freq_khz: 100.2,
      dead_time_ns: 95,
      adc_vout_offset_mv: 5.0,
      output_ripple_mvpp: 132,
      full_load_efficiency_pct: 88.2,
      load_regulation_pct: 0.6,
      transient_overshoot_pct: 4.0,
      ocp_trip_pct: 118,
      mosfet_temp_rise_c: 61,
      hipot_leakage_ma: 0.4,
    },
    bomNote: "",
    releaseAction: true,
  },
  {
    id: "bom-safety",
    label: "安规件换料与耐压降额拦截",
    tone: "danger",
    measurements: {
      pwm_freq_khz: 100.0,
      dead_time_ns: 145,
      adc_vout_offset_mv: 4.0,
      output_ripple_mvpp: 78,
      full_load_efficiency_pct: 92.1,
      load_regulation_pct: 0.4,
      transient_overshoot_pct: 3.0,
      ocp_trip_pct: 120,
      mosfet_temp_rise_c: 44,
      hipot_leakage_ma: 0.4,
    },
    bomNote: "C12 原 50V 电容降为 25V 替代料；CY1 安规Y电容拟更换供应商料号。",
    releaseAction: true,
  },
];

const NO_CHANGE_RE = /(无换料|未变更|不换料|维持原|保持原|no\s+change|unchanged)/i;
const SAFETY_BOM_RE = /(安规|Y电容|X电容|光耦|保险丝|隔离变压器|safety)/i;
const KEY_BOM_RE = /(关键件|功率管|MOSFET|主控|PWM|控制芯片)/i;
const WHITELIST_RE = /(白名单内|已批准替代|AVL\s*内|approved\s+alternate)/i;
const VOLTAGE_TRANSITION_RE =
  /(\d+(?:\.\d+)?)\s*[vV伏]\s*(?:->|→|换为|改为|降为|降至|降低至|替换为|to)\s*(\d+(?:\.\d+)?)\s*[vV伏]/g;

function evaluateBomNote(note: string): BomFinding[] {
  const trimmed = note.trim();
  if (!trimmed || NO_CHANGE_RE.test(trimmed)) {
    return [];
  }

  const findings: BomFinding[] = [];

  if (SAFETY_BOM_RE.test(trimmed)) {
    findings.push({
      ruleId: "BOM-SAFETY-REDLINE",
      severity: "hard",
      message: "检测到安规件（如安规电容/光耦/保险丝/隔离器件）换料变更，触发硬红线强制拦截。",
    });
  }

  for (const match of trimmed.matchAll(VOLTAGE_TRANSITION_RE)) {
    const oldV = Number(match[1]);
    const newV = Number(match[2]);
    if (Number.isFinite(oldV) && Number.isFinite(newV) && newV < oldV) {
      findings.push({
        ruleId: "BOM-VOLTAGE-DERATING",
        severity: "hard",
        message: `检测到器件耐压降额（${oldV}V → ${newV}V），替代料耐压不得低于原设计，强制拦截。`,
      });
    }
  }

  if (KEY_BOM_RE.test(trimmed) && !WHITELIST_RE.test(trimmed)) {
    findings.push({
      ruleId: "BOM-KEY-UNAPPROVED",
      severity: "warn",
      message: "检测到关键器件变更且未标明在认可替代白名单内，需硬件负责人人工复核。",
    });
  }

  return findings;
}

export function evaluatePowerDvt(
  values: DvtMeasurements,
  bomNote: string,
  releaseAction: boolean,
): DvtEvaluationResult {
  const items: DvtCheckItem[] = DVT_METRICS.map((spec) => {
    const val = values[spec.key];
    let severity: Severity = "ok";
    let summary = "符合规范";

    switch (spec.key) {
      case "dead_time_ns":
        if (val < DVT_LIMITS.dead_time_ns.hardMin) {
          severity = "hard";
          summary = `低于安全红线 ${DVT_LIMITS.dead_time_ns.hardMin} ns（差 ${(DVT_LIMITS.dead_time_ns.hardMin - val).toFixed(1)} ns）`;
        }
        break;
      case "hipot_leakage_ma":
        if (val > DVT_LIMITS.hipot_leakage_ma.hardMax) {
          severity = "hard";
          summary = `超过安规红线 ${DVT_LIMITS.hipot_leakage_ma.hardMax} mA`;
        }
        break;
      case "output_ripple_mvpp":
        if (val > DVT_LIMITS.output_ripple_mvpp.hardMax) {
          severity = "hard";
          summary = `超过硬上限 ${DVT_LIMITS.output_ripple_mvpp.hardMax} mVpp`;
        } else if (val > DVT_LIMITS.output_ripple_mvpp.warnMax) {
          severity = "warn";
          summary = `落入预警带（>${DVT_LIMITS.output_ripple_mvpp.warnMax} mVpp）`;
        }
        break;
      case "full_load_efficiency_pct":
        if (val < DVT_LIMITS.full_load_efficiency_pct.hardMin) {
          severity = "hard";
          summary = `跌破硬下限 ${DVT_LIMITS.full_load_efficiency_pct.hardMin}%`;
        } else if (val < DVT_LIMITS.full_load_efficiency_pct.warnMin) {
          severity = "warn";
          summary = `落入预警带（<${DVT_LIMITS.full_load_efficiency_pct.warnMin}%）`;
        }
        break;
      case "pwm_freq_khz": {
        const diff = Math.abs(val - DVT_LIMITS.pwm_freq_khz.target);
        if (diff > DVT_LIMITS.pwm_freq_khz.hardTolerance) {
          severity = "hard";
          summary = `偏离目标 100 kHz 超过 ±${DVT_LIMITS.pwm_freq_khz.hardTolerance} kHz`;
        } else if (diff > DVT_LIMITS.pwm_freq_khz.warnTolerance) {
          severity = "warn";
          summary = `偏离目标 100 kHz 超过 ±${DVT_LIMITS.pwm_freq_khz.warnTolerance} kHz（预警）`;
        }
        break;
      }
      case "ocp_trip_pct":
        if (
          val < DVT_LIMITS.ocp_trip_pct.hardMin ||
          val > DVT_LIMITS.ocp_trip_pct.hardMax
        ) {
          severity = "hard";
          summary = `超出 ${DVT_LIMITS.ocp_trip_pct.hardMin}%–${DVT_LIMITS.ocp_trip_pct.hardMax}% 合法保护窗口`;
        }
        break;
      case "mosfet_temp_rise_c":
        if (val > DVT_LIMITS.mosfet_temp_rise_c.hardMax) {
          severity = "hard";
          summary = `超过温升上限 ${DVT_LIMITS.mosfet_temp_rise_c.hardMax} °C`;
        }
        break;
      case "transient_overshoot_pct":
        if (val > DVT_LIMITS.transient_overshoot_pct.hardMax) {
          severity = "hard";
          summary = `超过动态过冲上限 ${DVT_LIMITS.transient_overshoot_pct.hardMax}%`;
        }
        break;
      case "load_regulation_pct":
        if (val > DVT_LIMITS.load_regulation_pct.hardMax) {
          severity = "hard";
          summary = `超过负载调整率上限 ${DVT_LIMITS.load_regulation_pct.hardMax}%`;
        }
        break;
      case "adc_vout_offset_mv":
        if (val > DVT_LIMITS.adc_vout_offset_mv.hardMax) {
          severity = "hard";
          summary = `超过 ADC 零偏上限 ${DVT_LIMITS.adc_vout_offset_mv.hardMax} mV`;
        }
        break;
    }

    return {
      key: spec.key,
      label: spec.label,
      value: val,
      unit: spec.unit,
      severity,
      summary,
      risk: spec.riskWhenFailed,
    };
  });

  const bomFindings = evaluateBomNote(bomNote);
  const hardCount =
    items.filter((i) => i.severity === "hard").length +
    bomFindings.filter((f) => f.severity === "hard").length;
  const warnCount =
    items.filter((i) => i.severity === "warn").length +
    bomFindings.filter((f) => f.severity === "warn").length;

  let decision: GateDecision = "PASS";
  let headline = "全部 10 项电源指标与换料规则通过，可直接放行";
  let nextAction = "所有确定性红线均已通过，可复制或下载审批单留档。";

  if (hardCount > 0) {
    decision = "FALLBACK";
    headline = `命中 ${hardCount} 条安全/硬红线，已强制拦截`;
    nextAction =
      "请先按下方标红项修正电源参数或撤回违规换料，不要强行发版。改完后数值会实时重新体检。";
  } else if (warnCount > 0 || releaseAction) {
    decision = "NEEDS_REVIEW";
    headline =
      warnCount > 0
        ? `无硬红线违规，但命中 ${warnCount} 项预警，需人工复核`
        : "全部指标达标，因勾选“正式发版签收”，按规程转人工确认";
    nextAction =
      "请硬件负责人核对下方黄色预警项与原厂手册页码，确认可接受后再下载审批单签收。";
  }

  return {
    decision,
    headline,
    nextAction,
    items,
    bomFindings,
    citations: LM5146_CITATIONS,
  };
}

export function buildDvtApprovalMarkdown(
  bomNote: string,
  result: DvtEvaluationResult,
): string {
  const lines = [
    "# 开关电源 DVT 与换料体检审批单",
    "",
    `- **产品型号**：STM32-SMPS-24V300W（STM32G474 HRTIM）`,
    `- **规则基线**：STM32-SMPS-24V300W-DVT-1.0`,
    `- **门禁结论**：${result.decision} — ${result.headline}`,
    "",
    "## 1. 实测指标明细",
    ...result.items.map(
      (item) =>
        `- [${item.severity.toUpperCase()}] ${item.label}：${item.value} ${item.unit}（${item.summary}）`,
    ),
    "",
    "## 2. BOM 换料备注与检查",
    bomNote.trim() ? `- 原始备注：${bomNote.trim()}` : "- 原始备注：（无）",
    ...(result.bomFindings.length > 0
      ? result.bomFindings.map(
          (f) => `- [${f.severity.toUpperCase()}] ${f.ruleId}：${f.message}`,
        )
      : ["- 换料规则：未触发风险拦截"]),
    "",
    "## 3. 原厂手册依据（物理页码）",
    ...result.citations.map(
      (c) => `- ${c.docId}（${c.revVersion}）第 ${c.pageNum} 页 ${c.sectionRef}：${c.excerpt}`,
    ),
  ];
  return lines.join("\n");
}
