import {
  domainLabel,
  formatTimestamp,
  stateBadgeTone,
} from "../lib";
import type { Run } from "../types";
import { AttemptTimeline } from "./AttemptTimeline";
import { Badge } from "./Badges";
import { PackPanel } from "./PackPanel";
import { Panel } from "./Panel";
import { ScopePanel } from "./ScopePanel";
import { StateTimeline } from "./StateTimeline";

export function RunDetail({
  run,
  generatedAt,
  source,
}: {
  run: Run;
  generatedAt: string;
  source: "demo" | "local";
}) {
  return (
    <div className="space-y-5">
      <section className="rounded-2xl border border-white/10 bg-gradient-to-br from-white/[0.06] to-white/[0.01] p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={stateBadgeTone(run.final_state)}>
                {run.final_state}
              </Badge>
              <Badge tone="neutral">Tier {run.tier}</Badge>
              <Badge tone="neutral">{domainLabel(run.domain_tag)}</Badge>
              {source === "local" ? <Badge tone="info">本地导入</Badge> : null}
            </div>
            <h1 className="mt-3 text-xl font-semibold tracking-tight text-white">
              {run.scenario_title}
            </h1>
            <p className="mt-1 font-mono text-xs text-slate-400">
              {run.task_id}
            </p>
          </div>
          <dl className="grid grid-cols-[auto_auto] gap-x-6 gap-y-1 text-[11px] text-slate-400">
            <dt className="uppercase tracking-wider">Base commit</dt>
            <dd
              className="font-mono text-slate-300"
              title={run.base_commit}
            >
              {run.base_commit.slice(0, 12) || "—"}
            </dd>
            <dt className="uppercase tracking-wider">Bundle 生成</dt>
            <dd>{generatedAt ? formatTimestamp(generatedAt) : "—"}</dd>
            <dt className="uppercase tracking-wider">Attempts</dt>
            <dd>{run.attempts.length}</dd>
            <dt className="uppercase tracking-wider">最后判定</dt>
            <dd className={run.last_attempt_passed ? "text-emerald-300" : "text-rose-300"}>
              {run.last_attempt_passed ? "PASS" : "FAIL"}
            </dd>
          </dl>
        </div>
        {run.fuse_reason ? (
          <p className="mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
            熔断原因：{run.fuse_reason}
          </p>
        ) : null}
      </section>

      <Panel
        index="01"
        title="四段式状态机与 Attempt 时间轴"
        hint="每次 Attempt 的门禁命令、耗时、退出码与归一化错误签名；点击切换查看历次尝试。"
      >
        <div className="space-y-4">
          <StateTimeline finalState={run.final_state} />
          <AttemptTimeline key={run.task_id} attempts={run.attempts} />
        </div>
      </Panel>

      <Panel
        index="02"
        title="Scope Guard 范围对照"
        hint="左侧为契约白名单，右侧为实际改动；越界文件以 HARD_RED_LINE 标记。"
      >
        <ScopePanel run={run} />
      </Panel>

      <Panel
        index="03"
        title="双包审批与交接"
        hint="通过态交接审查包，熔断态交接诊断包；均可一键复制或下载 Markdown。"
      >
        <PackPanel run={run} />
      </Panel>
    </div>
  );
}
