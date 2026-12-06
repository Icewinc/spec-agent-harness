import type { Attempt, GateResult, Run, RunBundle } from "./types";

export const DOMAIN_FILTERS = [
  { value: "all", label: "全部" },
  { value: "stm32-smps-dvt", label: "STM32 开关电源设计验证", primary: true },
  { value: "software-engineering", label: "研发代码切片" },
] as const;

const DOMAIN_LABELS: Record<string, string> = {
  "stm32-smps-dvt": "STM32 开关电源设计验证",
  "software-engineering": "研发代码切片",
};

export function domainLabel(tag: string): string {
  return DOMAIN_LABELS[tag] ?? tag;
}

const STATE_LABELS: Record<string, string> = {
  IDLE: "待命",
  PHASE_1_SCOUT: "摸底",
  PHASE_2_SPEC: "签合同",
  SPEC_FROZEN: "合同冻结",
  PHASE_3_EXECUTE: "施工",
  PHASE_4_REVIEW: "终审",
  DONE: "完工",
  REJECTED: "已拒绝",
  FUSE_BLOWN: "熔断",
  PASS: "通过",
  FAIL: "未通过",
  NEEDS_REVIEW: "需人工复核",
  FALLBACK: "强制拦截",
  PENDING: "等待中",
  COMPLETED: "已完成",
  FAILED: "失败",
  APPROVED: "已通过",
  PATCHED: "已修改",
  UNKNOWN: "未知",
};

export function stateLabel(state: string): string {
  return STATE_LABELS[state] ?? state;
}

const ACTION_LABELS: Record<string, string> = {
  no_new_dependencies: "不许新增依赖",
  no_public_signature_change: "不许改公开接口",
  no_any_type_bypass: "不许绕过类型检查",
  no_hard_limit_relaxation: "不许放宽安全红线",
  no_protected_engine_change: "不许修改受保护的核心代码",
};

export function actionLabel(action: string): string {
  return ACTION_LABELS[action] ?? action;
}

const FUSE_REASON_LABELS: Record<string, string> = {
  "hard red line violation": "触碰硬红线：改了不该改的文件，或违反了明令禁止的动作",
  "repeated identical error signature": "同一个错误连续出现了两次",
  "mechanical retry limit exceeded": "小修小补的重试次数已经用完",
  "review found hidden breakage or architecture violation":
    "终审发现隐藏的破坏或架构问题",
};

export function fuseReasonLabel(reason: string): string {
  return FUSE_REASON_LABELS[reason] ?? reason;
}

function asString(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : fallback;
}

function asNullableString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function asNullableNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

function asBoolean(value: unknown, fallback = false): boolean {
  return typeof value === "boolean" ? value : fallback;
}

function parseGate(raw: unknown): GateResult | null {
  if (typeof raw !== "object" || raw === null) {
    return null;
  }
  const data = raw as Record<string, unknown>;
  return {
    command: asString(data.command),
    exit_code: asNullableNumber(data.exit_code),
    timed_out: asBoolean(data.timed_out),
    duration_seconds: asNumber(data.duration_seconds),
    stdout_excerpt: asString(data.stdout_excerpt),
    stderr_excerpt: asString(data.stderr_excerpt),
    error_signature: asString(data.error_signature),
    passed: asBoolean(data.passed),
  };
}

function parseAttempt(raw: unknown, index: number): Attempt {
  const data =
    typeof raw === "object" && raw !== null
      ? (raw as Record<string, unknown>)
      : {};
  const gates = Array.isArray(data.gates)
    ? data.gates
        .map(parseGate)
        .filter((gate): gate is GateResult => gate !== null)
    : [];
  return {
    number: asNumber(data.number, index + 1),
    status: asString(data.status, "UNKNOWN"),
    changed_files: asStringArray(data.changed_files),
    scope_violations: asStringArray(data.scope_violations),
    scope_error: asNullableString(data.scope_error),
    failure_signature: asNullableString(data.failure_signature),
    gates,
  };
}

function parseRun(raw: unknown, index: number): Run {
  if (typeof raw !== "object" || raw === null) {
    throw new Error(`第 ${index + 1} 条记录格式不对`);
  }
  const data = raw as Record<string, unknown>;
  const taskId = asString(data.task_id);
  if (!taskId) {
    throw new Error(`第 ${index + 1} 条记录缺少任务编号`);
  }
  const attempts = Array.isArray(data.attempts)
    ? data.attempts.map(parseAttempt)
    : [];
  return {
    task_id: taskId,
    domain_tag: asString(data.domain_tag, "software-engineering"),
    scenario_title: asString(data.scenario_title, taskId),
    tier: asNumber(data.tier, 2),
    final_state: asString(data.final_state, "UNKNOWN"),
    last_attempt_passed: asBoolean(data.last_attempt_passed),
    base_commit: asString(data.base_commit),
    allowed_files: asStringArray(data.allowed_files),
    forbidden_actions: asStringArray(data.forbidden_actions),
    fuse_reason: asNullableString(data.fuse_reason),
    attempts,
    spec_raw: asString(data.spec_raw),
    review_pack_md: asNullableString(data.review_pack_md),
    escalation_packet_md: asNullableString(data.escalation_packet_md),
  };
}

export function parseRunBundle(raw: string): RunBundle {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error("文件内容不是有效的数据格式");
  }
  if (typeof parsed !== "object" || parsed === null) {
    throw new Error("数据文件的内容必须是一个对象");
  }
  const data = parsed as Record<string, unknown>;
  if (data.schema_version !== "1.0") {
    throw new Error(`不支持的数据格式版本：${String(data.schema_version)}`);
  }
  if (!Array.isArray(data.runs)) {
    throw new Error("数据文件里缺少运行记录列表");
  }
  return {
    schema_version: "1.0",
    generated_at: asString(data.generated_at),
    runs: data.runs.map(parseRun),
  };
}

export function filterRuns(runs: Run[], domain: string): Run[] {
  if (domain === "all") {
    return runs;
  }
  return runs.filter((run) => run.domain_tag === domain);
}

export function defaultTaskId(runs: Run[]): string {
  const preferred = runs.find(
    (run) =>
      run.domain_tag === "stm32-smps-dvt" &&
      (run.final_state === "PHASE_4_REVIEW" || run.final_state === "DONE"),
  );
  return preferred?.task_id ?? runs[0]?.task_id ?? "";
}

export type NodeStatus = "done" | "active" | "pending" | "failed";

export interface StateNode {
  key: string;
  label: string;
  status: NodeStatus;
}

const SEQUENCE: { key: string; label: string }[] = [
  { key: "PHASE_1_SCOUT", label: "摸底" },
  { key: "PHASE_2_SPEC", label: "签合同" },
  { key: "SPEC_FROZEN", label: "合同冻结" },
  { key: "PHASE_3_EXECUTE", label: "施工" },
  { key: "PHASE_4_REVIEW", label: "终审" },
  { key: "DONE", label: "完工" },
];

export function stateTimeline(finalState: string): StateNode[] {
  if (finalState === "FUSE_BLOWN" || finalState === "REJECTED") {
    const nodes: StateNode[] = SEQUENCE.slice(0, 4).map((node) => ({
      ...node,
      status: "done",
    }));
    nodes.push({
      key: finalState,
      label: finalState === "FUSE_BLOWN" ? "熔断" : "已拒绝",
      status: "failed",
    });
    return nodes;
  }
  const activeIndex = SEQUENCE.findIndex((node) => node.key === finalState);
  return SEQUENCE.map((node, index) => ({
    ...node,
    status:
      index < activeIndex
        ? "done"
        : index === activeIndex
          ? "active"
          : "pending",
  }));
}

export function allChangedFiles(run: Run): string[] {
  const files = new Set<string>();
  for (const attempt of run.attempts) {
    for (const file of attempt.changed_files) {
      files.add(file);
    }
  }
  return [...files].sort();
}

export function outOfScopeFiles(run: Run): string[] {
  const allowed = new Set(run.allowed_files);
  return allChangedFiles(run).filter((file) => !allowed.has(file));
}

export function scopeViolations(run: Run): string[] {
  const violations = new Set<string>();
  for (const attempt of run.attempts) {
    for (const violation of attempt.scope_violations) {
      violations.add(violation);
    }
  }
  return [...violations].sort();
}

export function extractDiff(markdown: string | null): string | null {
  if (!markdown) {
    return null;
  }
  const section = markdown.split("## 3. Git Diff")[1];
  if (!section) {
    return null;
  }
  const match = section.match(/(`{3,})(?:diff)?\n([\s\S]*?)\n\1/);
  return match ? match[2] : null;
}

export function stateBadgeTone(state: string): "ok" | "warn" | "danger" | "info" {
  if (state === "DONE" || state === "PASS") {
    return "ok";
  }
  if (state === "FUSE_BLOWN" || state === "REJECTED" || state === "FAIL") {
    return "danger";
  }
  if (state === "PHASE_4_REVIEW") {
    return "info";
  }
  return "warn";
}

export function formatTimestamp(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleString("zh-CN", { hour12: false });
}

export async function copyText(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  const copied = document.execCommand("copy");
  area.remove();
  if (!copied) {
    throw new Error("当前浏览器不支持自动复制");
  }
}

export function downloadText(filename: string, text: string): void {
  const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}
