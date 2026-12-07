import { useMemo, useState } from "react";

import { Badge } from "./Badges";
import {
  DVT_METRICS,
  DVT_PRESETS,
  buildDvtApprovalMarkdown,
  evaluatePowerDvt,
  type DvtMeasurements,
  type GateDecision,
} from "../rules/dvt";

function decisionBannerStyle(decision: GateDecision): string {
  if (decision === "PASS") {
    return "border-emerald-500/40 bg-emerald-500/15 text-emerald-100";
  }
  if (decision === "NEEDS_REVIEW") {
    return "border-amber-500/40 bg-amber-500/15 text-amber-100";
  }
  return "border-rose-500/45 bg-rose-500/15 text-rose-100";
}

function decisionLabel(decision: GateDecision): string {
  if (decision === "PASS") {
    return "直接放行 · PASS";
  }
  if (decision === "NEEDS_REVIEW") {
    return "转人工复核 · NEEDS_REVIEW";
  }
  return "强制拦截 · FALLBACK";
}

export function PowerDvtWorkbench() {
  const [measurements, setMeasurements] = useState<DvtMeasurements>(
    DVT_PRESETS[0].measurements,
  );
  const [bomNote, setBomNote] = useState<string>(DVT_PRESETS[0].bomNote);
  const [releaseAction, setReleaseAction] = useState<boolean>(
    DVT_PRESETS[0].releaseAction,
  );
  const [copied, setCopied] = useState(false);

  const result = useMemo(
    () => evaluatePowerDvt(measurements, bomNote, releaseAction),
    [measurements, bomNote, releaseAction],
  );

  const sortedItems = useMemo(() => {
    const rank = { hard: 0, warn: 1, ok: 2 } as const;
    return [...result.items].sort((a, b) => rank[a.severity] - rank[b.severity]);
  }, [result.items]);

  function applyPreset(presetId: string) {
    const preset = DVT_PRESETS.find((item) => item.id === presetId);
    if (!preset) {
      return;
    }
    setMeasurements({ ...preset.measurements });
    setBomNote(preset.bomNote);
    setReleaseAction(preset.releaseAction);
    setCopied(false);
  }

  function updateMetric(key: keyof DvtMeasurements, raw: string) {
    const num = Number(raw);
    if (Number.isNaN(num)) {
      return;
    }
    setMeasurements((prev) => ({ ...prev, [key]: num }));
  }

  async function copyApproval() {
    const md = buildDvtApprovalMarkdown(bomNote, result);
    try {
      await navigator.clipboard.writeText(md);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard may be unavailable in restricted contexts.
    }
  }

  function downloadApproval() {
    const md = buildDvtApprovalMarkdown(bomNote, result);
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `smps-dvt-approval-${result.decision.toLowerCase()}.md`;
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-white/[0.03] px-4 py-3">
        <div>
          <p className="text-xs font-medium text-slate-200">
            一键体验样例（也可直接在下方改任意数字或换料备注，右侧实时出体检结论）
          </p>
          <p className="mt-0.5 text-[11px] text-slate-400">
            规则基线：STM32-SMPS-24V300W（10 项电源指标 + BOM 安规/耐压降额校验）
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {DVT_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              onClick={() => applyPreset(preset.id)}
              className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                preset.tone === "ok"
                  ? "border-emerald-400/35 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20"
                  : preset.tone === "warn"
                    ? "border-amber-400/35 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20"
                    : "border-rose-400/35 bg-rose-500/10 text-rose-200 hover:bg-rose-500/20"
              }`}
            >
              {preset.label}
            </button>
          ))}
        </div>
      </div>

      <div className="grid gap-5 lg:grid-cols-12">
        <section className="space-y-4 rounded-2xl border border-white/10 bg-white/[0.025] p-5 lg:col-span-6">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-100">
              输入区 · 10 项开关电源实测参数
            </h2>
            <span className="text-[11px] text-slate-400">改数即刻重算</span>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            {DVT_METRICS.map((spec) => (
              <label
                key={spec.key}
                className="flex flex-col gap-1 rounded-xl border border-white/10 bg-black/25 px-3 py-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium text-slate-200">
                    {spec.label}
                  </span>
                  {spec.safetyCritical ? (
                    <Badge tone="danger">安全红线</Badge>
                  ) : null}
                </div>
                <div className="flex items-center gap-2">
                  <input
                    type="number"
                    step={spec.step}
                    value={measurements[spec.key]}
                    onChange={(event) => updateMetric(spec.key, event.target.value)}
                    className="w-full rounded-lg border border-white/15 bg-slate-950/70 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-sky-400 focus:outline-none"
                  />
                  <span className="shrink-0 font-mono text-[11px] text-slate-400">
                    {spec.unit}
                  </span>
                </div>
                <span className="text-[10px] text-slate-500">{spec.rangeHint}</span>
              </label>
            ))}
          </div>

          <div className="space-y-2 border-t border-white/10 pt-4">
            <label className="block text-xs font-medium text-slate-200">
              BOM 换料备注（可选，支持自由输入中英文备注）
            </label>
            <textarea
              rows={3}
              value={bomNote}
              onChange={(event) => setBomNote(event.target.value)}
              placeholder="例如：C12 原 50V 换为 25V；或 CY1 安规Y电容更换料号"
              className="w-full rounded-xl border border-white/15 bg-black/30 p-3 text-xs leading-relaxed text-slate-200 focus:border-sky-400 focus:outline-none"
            />
            <label className="flex cursor-pointer items-center gap-2 pt-1 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={releaseAction}
                onChange={(event) => setReleaseAction(event.target.checked)}
                className="h-3.5 w-3.5 rounded border-white/20 bg-black/40"
              />
              <span>本次为正式发版/量产签收动作（勾选后即使全绿也强制转人工复核）</span>
            </label>
          </div>
        </section>

        <section className="space-y-4 rounded-2xl border border-white/10 bg-white/[0.025] p-5 lg:col-span-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-100">
              实时体检结果与处置建议
            </h2>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => {
                  void copyApproval();
                }}
                className="rounded-lg border border-sky-400/35 bg-sky-500/15 px-2.5 py-1 text-[11px] font-medium text-sky-200 hover:bg-sky-500/25"
              >
                {copied ? "已复制审批单" : "复制审批单"}
              </button>
              <button
                type="button"
                onClick={downloadApproval}
                className="rounded-lg border border-white/15 bg-white/5 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-white/10"
              >
                下载 Markdown
              </button>
            </div>
          </div>

          <div
            className={`rounded-xl border px-4 py-3.5 ${decisionBannerStyle(result.decision)}`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-bold">{decisionLabel(result.decision)}</span>
            </div>
            <p className="mt-1 text-xs font-medium">{result.headline}</p>
            <p className="mt-1.5 text-[11px] opacity-90">
              下一步怎么操作：{result.nextAction}
            </p>
          </div>

          {result.bomFindings.length > 0 ? (
            <div className="space-y-2">
              <p className="text-xs font-semibold text-slate-200">
                BOM 换料规则命中（{result.bomFindings.length} 条）
              </p>
              <ul className="space-y-2">
                {result.bomFindings.map((finding) => (
                  <li
                    key={`${finding.ruleId}-${finding.message}`}
                    className={`rounded-xl border px-3 py-2 text-xs ${
                      finding.severity === "hard"
                        ? "border-rose-500/35 bg-rose-500/10 text-rose-100"
                        : "border-amber-500/35 bg-amber-500/10 text-amber-100"
                    }`}
                  >
                    <div className="flex items-center gap-2">
                      <Badge tone={finding.severity === "hard" ? "danger" : "warn"}>
                        {finding.severity === "hard" ? "硬红线拦截" : "需复核"}
                      </Badge>
                      <span className="font-mono text-[11px] opacity-80">
                        {finding.ruleId}
                      </span>
                    </div>
                    <p className="mt-1 leading-relaxed">{finding.message}</p>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="space-y-2">
            <p className="text-xs font-semibold text-slate-200">
              10 项电源指标逐项核对（异常项自动置顶）
            </p>
            <ul className="max-h-72 space-y-1.5 overflow-auto pr-1">
              {sortedItems.map((item) => (
                <li
                  key={item.key}
                  className={`rounded-xl border px-3 py-2 text-xs ${
                    item.severity === "hard"
                      ? "border-rose-500/35 bg-rose-500/10"
                      : item.severity === "warn"
                        ? "border-amber-500/35 bg-amber-500/10"
                        : "border-white/10 bg-black/20"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Badge
                        tone={
                          item.severity === "hard"
                            ? "danger"
                            : item.severity === "warn"
                              ? "warn"
                              : "ok"
                        }
                      >
                        {item.severity === "hard"
                          ? "超标拦截"
                          : item.severity === "warn"
                            ? "预警"
                            : "通过"}
                      </Badge>
                      <span className="font-medium text-slate-100">{item.label}</span>
                    </div>
                    <span className="font-mono text-slate-200">
                      {item.value} {item.unit}
                    </span>
                  </div>
                  {item.severity !== "ok" ? (
                    <p className="mt-1 text-[11px] leading-relaxed text-slate-300">
                      {item.summary}。风险说明：{item.risk}
                    </p>
                  ) : null}
                </li>
              ))}
            </ul>
          </div>

          <div className="space-y-2 border-t border-white/10 pt-3">
            <p className="text-xs font-semibold text-slate-200">
              原厂官方手册依据（物理页码可溯源）
            </p>
            <ul className="space-y-2">
              {result.citations.map((c) => (
                <li
                  key={`${c.docId}-${c.pageNum}-${c.sectionRef}`}
                  className="rounded-xl border border-white/10 bg-black/25 px-3 py-2 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-[11px] text-sky-300">
                      {c.docId}（{c.revVersion}）· 第 {c.pageNum} 页 · {c.sectionRef}
                    </span>
                    <a
                      href={c.sourceUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="text-[11px] text-sky-300 underline hover:text-sky-200"
                    >
                      查看原厂 PDF
                    </a>
                  </div>
                  <p className="mt-1 font-mono text-[11px] text-slate-400">
                    {c.excerpt}
                  </p>
                </li>
              ))}
            </ul>
          </div>
        </section>
      </div>
    </div>
  );
}
