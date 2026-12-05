import { useCallback, useEffect, useRef, useState } from "react";

import { Badge } from "./Badges";
import { Panel } from "./Panel";
import type { PlatformEvent, PlatformJob } from "../types";

// The backend emits named SSE events; EventSource only routes unnamed messages
// to onmessage, so every known type is registered explicitly.
const SSE_EVENT_TYPES = [
  "state_changed",
  "rule_hit",
  "tool_called",
  "gate_decided",
  "review_recorded",
  "error",
] as const;

const TERMINAL_STATES = new Set(["COMPLETED", "FAILED"]);
const SAMPLE_LOG = `Guru Meditation Error: Core 0 panic'ed (StoreProhibited). Exception was unhandled.
Core 0 register dump:
PC      : 0x400e14ed  EXCCAUSE: 0x0000001d
EXCVADDR: 0x00000000

Backtrace: 0x400e14ed:0x3ffb5030`;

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

function newIdempotencyKey(): string {
  // A fresh key per submission; the server still deduplicates identical
  // retries because the payload is identical.
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `console-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function PlatformPanel({ apiBase }: { apiBase: string }) {
  const [jobId, setJobId] = useState<string>("");
  const [job, setJob] = useState<PlatformJob | null>(null);
  const [events, setEvents] = useState<PlatformEvent[]>([]);
  const [rawLog, setRawLog] = useState(SAMPLE_LOG);
  const [apiKey, setApiKey] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reviewState, setReviewState] = useState<"idle" | "done">("idle");
  const sourceRef = useRef<EventSource | null>(null);

  const authHeaders = useCallback(
    (): Record<string, string> =>
      apiKey.trim() ? { "X-API-Key": apiKey.trim() } : {},
    [apiKey],
  );

  const fetchJob = useCallback(
    async (id: string) => {
      try {
        const response = await fetch(`${apiBase}/api/v1/jobs/${id}`);
        if (!response.ok) {
          return;
        }
        setJob((await response.json()) as PlatformJob);
      } catch {
        // Stay on the last known state rather than blanking the panel.
      }
    },
    [apiBase],
  );

  const submit = useCallback(async () => {
    setBusy(true);
    setError(null);
    setReviewState("idle");
    setEvents([]);
    try {
      const response = await fetch(`${apiBase}/api/v1/jobs`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders() },
        body: JSON.stringify({
          idempotency_key: newIdempotencyKey(),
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
  }, [apiBase, authHeaders, rawLog]);

  useEffect(() => {
    if (!jobId) {
      return;
    }
    setJob(null);
    void fetchJob(jobId);

    const source = new EventSource(`${apiBase}/api/v1/jobs/${jobId}/events`);
    sourceRef.current = source;

    const onEvent = (event: MessageEvent<string>) => {
      try {
        const parsed = JSON.parse(event.data) as PlatformEvent;
        setEvents((previous) => {
          if (previous.some((item) => item.event_id === parsed.event_id)) {
            return previous;
          }
          return [...previous, parsed];
        });
        if (
          parsed.event_type === "state_changed" &&
          typeof parsed.payload.state === "string" &&
          TERMINAL_STATES.has(parsed.payload.state)
        ) {
          void fetchJob(jobId);
          source.close();
        }
      } catch {
        // A malformed frame is skipped; the next one may be valid.
      }
    };

    for (const type of SSE_EVENT_TYPES) {
      source.addEventListener(type, onEvent as EventListener);
    }
    source.onmessage = onEvent;

    return () => {
      source.close();
      sourceRef.current = null;
    };
  }, [apiBase, fetchJob, jobId]);

  const submitReview = useCallback(
    async (decision: "APPROVED" | "REJECTED") => {
      if (!job) {
        return;
      }
      setBusy(true);
      setError(null);
      try {
        const response = await fetch(
          `${apiBase}/api/v1/jobs/${job.job_id}/review`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json", ...authHeaders() },
            body: JSON.stringify({
              reviewer: "console-operator",
              decision,
              correction_notes: "",
              promote_to_golden: false,
            }),
          },
        );
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        setReviewState("done");
        void fetchJob(job.job_id);
      } catch (cause) {
        setError(
          cause instanceof Error ? cause.message : "审核提交失败（需 X-API-Key？）",
        );
      } finally {
        setBusy(false);
      }
    },
    [apiBase, authHeaders, fetchJob, job],
  );

  const citations = job?.result_payload?.citations ?? [];
  const canReview =
    job !== null &&
    TERMINAL_STATES.has(job.current_state) &&
    job.gate_decision !== "PENDING";

  return (
    <Panel
      index="04"
      title="实时服务模式（本地 Platform API）"
      hint="把串口日志提交给本地 FastAPI 服务，经 SSE 实时接收状态机事件与门控结论。"
    >
      <div className="space-y-4">
        <p className="text-xs leading-relaxed text-slate-400">
          当前连接 <code className="font-mono text-slate-300">{apiBase}</code>。
          该模式仅在显式配置{" "}
          <code className="font-mono">VITE_RD_GATE_API_BASE</code> 时启用；GitHub
          Pages 上的静态演示不依赖它。
        </p>

        <textarea
          value={rawLog}
          onChange={(event) => setRawLog(event.target.value)}
          rows={7}
          spellCheck={false}
          className="w-full rounded-lg border border-white/10 bg-black/30 p-3 font-mono text-[11px] leading-relaxed text-slate-200"
        />

        <div className="flex flex-wrap items-center gap-2">
          <input
            type="password"
            value={apiKey}
            onChange={(event) => setApiKey(event.target.value)}
            placeholder="X-API-Key（服务未启用鉴权可留空）"
            className="min-w-0 flex-1 rounded-lg border border-white/10 bg-black/30 px-3 py-1.5 text-xs text-slate-200"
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
        </div>

        {error ? (
          <p className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
            {error}。请确认本地服务已启动，且 CORS 白名单包含本页来源。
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
              {job.final_human_decision ? (
                <Badge tone="ok">人工 {job.final_human_decision}</Badge>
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

            {citations.length ? (
              <div className="space-y-1.5">
                <p className="text-[11px] uppercase tracking-wider text-slate-500">
                  受控文档引用 · physical page
                </p>
                <ul className="space-y-1.5">
                  {citations.map((citation) => (
                    <li
                      key={`${citation.doc_id}-${citation.page_num}-${citation.section_ref}`}
                      className="rounded-lg border border-white/10 bg-white/[0.02] px-3 py-1.5 text-xs text-slate-300"
                    >
                      <span className="font-mono text-[11px] text-sky-300/80">
                        {citation.doc_id} {citation.rev_version} · p.
                        {citation.page_num}
                      </span>{" "}
                      <span className="text-slate-400">{citation.section_ref}</span>
                      <p className="mt-1 text-[11px] leading-relaxed text-slate-400">
                        {citation.excerpt}
                      </p>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}

            <details className="rounded-lg border border-white/10 bg-black/20">
              <summary className="cursor-pointer px-3 py-2 text-xs text-slate-300 hover:text-white">
                SSE 事件流（{events.length} 条）
              </summary>
              <pre className="max-h-64 overflow-auto border-t border-white/10 p-3 font-mono text-[11px] leading-relaxed text-slate-300">
                {events
                  .map(
                    (event) =>
                      `#${event.event_id} ${event.step_name} ${event.event_type}`,
                  )
                  .join("\n")}
              </pre>
            </details>

            {canReview ? (
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] uppercase tracking-wider text-slate-500">
                  人工审签
                </span>
                <button
                  type="button"
                  disabled={busy || reviewState === "done"}
                  onClick={() => {
                    void submitReview("APPROVED");
                  }}
                  className="rounded-lg border border-emerald-400/40 bg-emerald-500/15 px-3 py-1.5 text-xs font-medium text-emerald-200 transition-colors hover:bg-emerald-500/25 disabled:opacity-50"
                >
                  通过 APPROVED
                </button>
                <button
                  type="button"
                  disabled={busy || reviewState === "done"}
                  onClick={() => {
                    void submitReview("REJECTED");
                  }}
                  className="rounded-lg border border-rose-400/40 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-200 transition-colors hover:bg-rose-500/25 disabled:opacity-50"
                >
                  驳回 REJECTED
                </button>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
    </Panel>
  );
}
