import { useMemo, useState } from "react";

import { Badge } from "./Badges";
import type { GateDecision } from "../rules/dvt";
import {
  ESP32_PRESETS,
  diagnoseEsp32Panic,
  type Esp32RevVersion,
} from "../rules/esp32";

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
    return "命中受控依据 · PASS";
  }
  if (decision === "NEEDS_REVIEW") {
    return "转人工排查 · NEEDS_REVIEW";
  }
  return "强制拒答拦截 · FALLBACK";
}

export function Esp32PanicWorkbench() {
  const [rawLog, setRawLog] = useState<string>(ESP32_PRESETS[0].rawLog);
  const [revVersion, setRevVersion] = useState<Esp32RevVersion>(
    ESP32_PRESETS[0].revVersion,
  );

  const result = useMemo(
    () => diagnoseEsp32Panic(rawLog, revVersion),
    [rawLog, revVersion],
  );

  function applyPreset(presetId: string) {
    const preset = ESP32_PRESETS.find((item) => item.id === presetId);
    if (!preset) {
      return;
    }
    setRawLog(preset.rawLog);
    setRevVersion(preset.revVersion);
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-white/[0.03] px-4 py-3">
        <div>
          <p className="text-xs font-medium text-slate-200">
            粘贴真实 ESP32 串口死机日志，或点右侧样例体验「版本隔离」与「防瞎编拒答」
          </p>
          <p className="mt-0.5 text-[11px] text-slate-400">
            只依据现行有效官方 ESP32 Errata（v3.1）作答，每条结论必须给出物理页码出处
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {ESP32_PRESETS.map((preset) => (
            <button
              key={preset.id}
              type="button"
              onClick={() => applyPreset(preset.id)}
              className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                preset.tone === "ok"
                  ? "border-emerald-400/35 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20"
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
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-100">
              输入区 · ESP32 串口崩溃日志
            </h2>
            <div className="flex items-center gap-1.5 text-xs">
              <span className="text-slate-400">勘误手册版本：</span>
              <button
                type="button"
                onClick={() => setRevVersion("v3.1")}
                className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium ${
                  revVersion === "v3.1"
                    ? "border-emerald-400/50 bg-emerald-500/20 text-emerald-100"
                    : "border-white/10 bg-white/5 text-slate-400 hover:text-slate-200"
                }`}
              >
                v3.1（现行有效）
              </button>
              <button
                type="button"
                onClick={() => setRevVersion("v2.6")}
                className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium ${
                  revVersion === "v2.6"
                    ? "border-rose-400/50 bg-rose-500/20 text-rose-100"
                    : "border-white/10 bg-white/5 text-slate-400 hover:text-slate-200"
                }`}
              >
                v2.6（已作废旧版）
              </button>
            </div>
          </div>

          <textarea
            rows={11}
            spellCheck={false}
            value={rawLog}
            onChange={(event) => setRawLog(event.target.value)}
            placeholder="在此粘贴 ESP-IDF 串口 Guru Meditation Error 崩溃日志..."
            className="w-full rounded-xl border border-white/15 bg-black/35 p-3 font-mono text-xs leading-relaxed text-slate-200 focus:border-sky-400 focus:outline-none"
          />

          <p className="text-[11px] leading-relaxed text-slate-400">
            小提示：试着把上方手册版本切到{" "}
            <strong className="text-rose-300">v2.6（已作废旧版）</strong>
            ，或在日志里随便改出一个不存在的编号（如 <code className="font-mono">ERR-999</code>
            ），观察右侧如何立刻亮红灯拒答。
          </p>
        </section>

        <section className="space-y-4 rounded-2xl border border-white/10 bg-white/[0.025] p-5 lg:col-span-6">
          <h2 className="text-sm font-semibold text-slate-100">
            实时解析与官方勘误核对结果
          </h2>

          <div
            className={`rounded-xl border px-4 py-3.5 ${decisionBannerStyle(result.decision)}`}
          >
            <div className="text-sm font-bold">{decisionLabel(result.decision)}</div>
            <p className="mt-1 text-xs font-medium">{result.headline}</p>
            <p className="mt-1.5 text-[11px] opacity-90">
              下一步怎么操作：{result.nextAction}
            </p>
          </div>

          <div className="space-y-2">
            <p className="text-xs font-semibold text-slate-200">
              确定性日志字段解析（纯代码抽取，零大模型猜测）
            </p>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
              <div className="rounded-xl border border-white/10 bg-black/25 px-3 py-2">
                <p className="text-[10px] text-slate-500">核心号 Core</p>
                <p className="mt-0.5 font-mono text-xs text-slate-100">
                  {result.parsed.coreId !== null ? `Core ${result.parsed.coreId}` : "未检出"}
                </p>
              </div>
              <div className="rounded-xl border border-white/10 bg-black/25 px-3 py-2">
                <p className="text-[10px] text-slate-500">异常码 EXCCAUSE</p>
                <p className="mt-0.5 font-mono text-xs text-slate-100">
                  {result.parsed.exccause ?? "未检出"}
                </p>
              </div>
              <div className="rounded-xl border border-white/10 bg-black/25 px-3 py-2">
                <p className="text-[10px] text-slate-500">指令地址 PC</p>
                <p className="mt-0.5 font-mono text-xs text-slate-100">
                  {result.parsed.pc ?? "未检出"}
                </p>
              </div>
              <div className="rounded-xl border border-white/10 bg-black/25 px-3 py-2 sm:col-span-2">
                <p className="text-[10px] text-slate-500">异常类型 Guru Reason</p>
                <p className="mt-0.5 font-mono text-xs text-slate-100">
                  {result.parsed.guruReason ?? "未检出"}
                </p>
              </div>
              <div className="rounded-xl border border-white/10 bg-black/25 px-3 py-2">
                <p className="text-[10px] text-slate-500">回溯栈帧数</p>
                <p className="mt-0.5 font-mono text-xs text-slate-100">
                  {result.parsed.backtraceCount} 帧
                </p>
              </div>
            </div>
            {result.parsed.mentionedCodes.length > 0 ? (
              <div className="flex flex-wrap items-center gap-1.5 pt-1 text-xs">
                <span className="text-slate-400">日志提及编号：</span>
                {result.parsed.mentionedCodes.map((code) => (
                  <Badge
                    key={code}
                    tone={result.unknownCodes.includes(code) ? "danger" : "info"}
                  >
                    {code}
                    {result.unknownCodes.includes(code) ? "（库中无此项）" : ""}
                  </Badge>
                ))}
              </div>
            ) : null}
          </div>

          <div className="space-y-2 border-t border-white/10 pt-3">
            <p className="text-xs font-semibold text-slate-200">
              命中的官方 ESP32 Errata 原文（物理页码可核验）
            </p>
            {result.citations.length === 0 ? (
              <p className="rounded-xl border border-dashed border-white/10 px-3 py-4 text-center text-xs text-slate-400">
                当前未返回受控文档引用（已拦截或需人工排查）。
              </p>
            ) : (
              <ul className="space-y-2">
                {result.citations.map((c) => (
                  <li
                    key={`${c.docId}-${c.pageNum}-${c.sectionRef}`}
                    className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-2.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono text-[11px] text-emerald-200">
                        {c.docId}（{c.revVersion}）· 第 {c.pageNum} 页 · {c.sectionRef}
                      </span>
                      <a
                        href={c.sourceUrl}
                        target="_blank"
                        rel="noreferrer"
                        className="text-[11px] text-sky-300 underline hover:text-sky-200"
                      >
                        打开 Espressif 官方 PDF
                      </a>
                    </div>
                    <p className="mt-1.5 font-mono text-[11px] leading-relaxed text-slate-200">
                      {c.excerpt}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
