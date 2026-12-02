import { useState } from "react";

import { stateBadgeTone } from "../lib";
import type { Attempt, GateResult } from "../types";
import { Badge } from "./Badges";

function attemptTone(status: string): "ok" | "danger" | "warn" {
  if (status === "PASS") {
    return "ok";
  }
  return status === "FUSE_BLOWN" ? "danger" : "warn";
}

function GateRow({ gate }: { gate: GateResult }) {
  const detail = gate.timed_out
    ? "timeout"
    : gate.exit_code === null
      ? "n/a"
      : String(gate.exit_code);
  const output = gate.stderr_excerpt || gate.stdout_excerpt;

  return (
    <div className="border-t border-white/5 px-4 py-3 first:border-t-0">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <code className="min-w-0 flex-1 break-all font-mono text-xs text-slate-200">
          {gate.command}
        </code>
        <Badge tone={gate.passed ? "ok" : "danger"}>
          {gate.passed ? "PASS" : "FAIL"}
        </Badge>
        <span className="font-mono text-[11px] text-slate-400">
          {gate.duration_seconds.toFixed(2)}s
        </span>
        <span className="font-mono text-[11px] text-slate-500">exit {detail}</span>
        {gate.error_signature ? (
          <span
            className="font-mono text-[11px] text-rose-300/80"
            title="归一化错误签名 sha256[:16]"
          >
            sig:{gate.error_signature}
          </span>
        ) : null}
      </div>
      {!gate.passed && output ? (
        <details className="mt-2">
          <summary className="cursor-pointer text-[11px] text-slate-400 hover:text-slate-200">
            查看诊断输出
          </summary>
          <pre className="mt-2 max-h-56 overflow-auto rounded-lg border border-white/10 bg-black/40 p-3 font-mono text-[11px] leading-relaxed text-slate-300">
            {output}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

export function AttemptTimeline({ attempts }: { attempts: Attempt[] }) {
  const [selected, setSelected] = useState(attempts.length - 1);
  const attempt = attempts[selected] ?? attempts[attempts.length - 1] ?? null;

  if (attempts.length === 0) {
    return (
      <p className="rounded-xl border border-dashed border-white/10 px-4 py-6 text-center text-xs text-slate-400">
        该 Run 没有记录到 Attempt，通常是 Spec 解析或工作区校验在进入执行前就被阻断。
      </p>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        {attempts.map((item, index) => (
          <button
            key={item.number}
            type="button"
            onClick={() => setSelected(index)}
            className={`flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs transition-colors ${
              index === selected
                ? "border-sky-400/50 bg-sky-500/15 text-sky-100"
                : "border-white/10 bg-white/[0.02] text-slate-300 hover:bg-white/5"
            }`}
          >
            <span className="font-mono text-[11px] text-slate-400">
              #{item.number}
            </span>
            <Badge tone={attemptTone(item.status)}>{item.status}</Badge>
            {item.failure_signature ? (
              <span className="font-mono text-[10px] text-rose-300/80">
                {item.failure_signature.slice(0, 8)}
              </span>
            ) : null}
          </button>
        ))}
      </div>

      {attempt ? (
        <div className="overflow-hidden rounded-xl border border-white/10 bg-black/20">
          <div className="flex flex-wrap items-center gap-3 border-b border-white/10 bg-white/[0.02] px-4 py-2.5">
            <span className="font-mono text-[11px] text-slate-400">
              ATTEMPT {attempt.number}
            </span>
            <Badge tone={stateBadgeTone(attempt.status)}>{attempt.status}</Badge>
            <span className="text-[11px] text-slate-400">
              {attempt.gates.length} 条门禁
            </span>
            <span className="text-[11px] text-slate-400">
              {attempt.changed_files.length} 个改动文件
            </span>
            {attempt.failure_signature ? (
              <span className="font-mono text-[11px] text-rose-300/80">
                failure signature: {attempt.failure_signature}
              </span>
            ) : null}
          </div>
          {attempt.scope_error ? (
            <p className="border-b border-white/5 px-4 py-2 text-xs text-rose-300">
              Scope error: {attempt.scope_error}
            </p>
          ) : null}
          {attempt.gates.length > 0 ? (
            attempt.gates.map((gate) => (
              <GateRow key={`${attempt.number}-${gate.command}`} gate={gate} />
            ))
          ) : (
            <p className="px-4 py-4 text-xs text-slate-400">
              本次 Attempt 未执行门禁命令。
            </p>
          )}
        </div>
      ) : null}
    </div>
  );
}
