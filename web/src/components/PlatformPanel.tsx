import { useCallback, useEffect, useState } from "react";

import { Badge } from "./Badges";
import { Panel } from "./Panel";

/** A job as returned by GET /api/v1/jobs/{job_id}. */
interface PlatformJob {
  job_id: string;
  job_type: string;
  target_component: string;
  rev_version: string;
  current_state: string;
  gate_decision: string;
  final_human_decision: string | null;
  result_payload: {
    decision?: string;
    findings?: string[];
    rule_hits?: { rule_id: string; severity: string; message: string }[];
    fast_path?: boolean;
  } | null;
  events: {
    event_id: number;
    step_name: string;
    event_type: string;
    payload: Record<string, unknown>;
  }[];
}

function decisionTone(decision: string): "ok" | "warn" | "danger" | "info" {
  if (decision === "PASS") {
    return "ok";
  }
  if (decision === "FALLBACK") {
    return "danger";
  }
  if (decision === "NEEDS_REVIEW") {
    return "warn";
  }
  return "info";
}

const SAMPLE_LOG = `Guru Meditation Error: Core 0 panic'ed (StoreProhibited). Exception was unhandled.
Core 0 register dump:
PC      : 0x400e14ed  EXCCAUSE: 0x0000001d
EXCVADDR: 0x00000000

Backtrace: 0x400e14ed:0x3ffb5030`;

export function PlatformPanel({ apiBase }: { apiBase: string }) {
  const [jobId, setJobId] = useState<string>("");
  const [job, setJob] = useState<PlatformJob | null>(null);
  const [rawLog, setRawLog] = useState(SAMPLE_LOG);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      const response = await fetch(`${apiBase}/api/v1/jobs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          idempotency_key: `console-${rawLog.length}-${rawLog.slice(0, 24)}`,
          job_type: "esp32_panic",
          target_component: "ESP32",
          rev_version: "v3.1",
          input_payload: {
            raw_log: rawLog,
            chip_rev: "v3.0",
            idf_version: "v4.4.6",
            release_action: false,
          },
        }),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const created = (await response.json()) as { job_id: string };
      setJobId(created.job_id);
    } catch (cause) {
      setError(
        cause instanceof Error ? cause.message : "无法连接本地 Platform 服务",
      );
    } finally {
      setBusy(false);
    }
  }, [apiBase, rawLog]);

  useEffect(() => {
    if (!jobId) {
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const response = await fetch(`${apiBase}/api/v1/jobs/${jobId}`);
        if (!response.ok || cancelled) {
          return;
        }
        setJob((await response.json()) as PlatformJob);
      } catch {
        // The panel stays on the last known state rather than blanking out.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [apiBase, jobId]);

  return (
    <Panel
      index="04"
      title="实时服务模式（本地 Platform API）"
      hint="把串口日志提交给本地 FastAPI 服务，走版本隔离检索与确定性三态门禁。"
    >
      <div className="space-y-4">
        <p className="text-xs leading-relaxed text-slate-400">
          当前连接 <code className="font-mono text-slate-300">{apiBase}</code>。
          该模式仅在显式配置 <code className="font-mono">VITE_RD_GATE_API_BASE</code>{" "}
          时启用；GitHub Pages 上的静态演示不依赖它。
        </p>

        <textarea
          value={rawLog}
          onChange={(event) => setRawLog(event.target.value)}
          rows={8}
          spellCheck={false}
          className="w-full rounded-lg border border-white/10 bg-black/30 p-3 font-mono text-[11px] leading-relaxed text-slate-200"
        />

        <button
          type="button"
          onClick={() => {
            void submit();
          }}
          disabled={busy}
          className="rounded-lg border border-sky-400/40 bg-sky-500/15 px-3 py-1.5 text-xs font-medium text-sky-200 transition-colors hover:bg-sky-500/25 disabled:opacity-50"
        >
          {busy ? "提交中…" : "提交诊断"}
        </button>

        {error ? (
          <p className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
            提交失败：{error}。请确认本地服务已启动，且 CORS 白名单包含本页来源。
          </p>
        ) : null}

        {job ? (
          <div className="space-y-3 rounded-xl border border-white/10 bg-black/20 p-4">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={decisionTone(job.gate_decision)}>
                {job.gate_decision}
              </Badge>
              <Badge tone="neutral">{job.current_state}</Badge>
              <Badge tone="neutral">
                {job.target_component} {job.rev_version}
              </Badge>
              {job.result_payload?.fast_path ? (
                <Badge tone="info">快通道直出</Badge>
              ) : null}
            </div>

            {job.result_payload?.rule_hits?.length ? (
              <ul className="space-y-1.5">
                {job.result_payload.rule_hits.map((hit) => (
                  <li
                    key={hit.rule_id}
                    className="rounded-lg border border-white/10 bg-white/[0.02] px-3 py-1.5 text-xs text-slate-300"
                  >
                    <span className="font-mono text-[11px] text-rose-300/80">
                      {hit.rule_id}
                    </span>{" "}
                    {hit.message}
                  </li>
                ))}
              </ul>
            ) : null}

            <details className="rounded-lg border border-white/10 bg-black/20">
              <summary className="cursor-pointer px-3 py-2 text-xs text-slate-300 hover:text-white">
                事件流（{job.events.length} 条）
              </summary>
              <pre className="max-h-64 overflow-auto border-t border-white/10 p-3 font-mono text-[11px] leading-relaxed text-slate-300">
                {job.events
                  .map(
                    (event) =>
                      `#${event.event_id} ${event.step_name} ${event.event_type}`,
                  )
                  .join("\n")}
              </pre>
            </details>
          </div>
        ) : null}
      </div>
    </Panel>
  );
}
