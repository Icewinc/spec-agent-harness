import {
  domainLabel,
  formatTimestamp,
  fuseReasonLabel,
  stateBadgeTone,
  stateLabel,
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
                {stateLabel(run.final_state)}
              </Badge>
              <Badge tone="neutral">任务等级 {run.tier}</Badge>
              <Badge tone="neutral">{domainLabel(run.domain_tag)}</Badge>
              {source === "local" ? <Badge tone="info">本地导入</Badge> : null}
            </div>
            <h1 className="mt-3 text-xl font-semibold tracking-tight text-white">
              {run.scenario_title}
            </h1>
            <p className="mt-1 text-xs text-slate-400">
              任务编号：<span className="font-mono">{run.task_id}</span>
            </p>
          </div>
          <dl className="grid grid-cols-[auto_auto] gap-x-6 gap-y-1 text-[11px] text-slate-400">
            <dt className="tracking-wider">开工版本</dt>
            <dd
              className="font-mono text-slate-300"
              title={run.base_commit}
            >
              {run.base_commit.slice(0, 12) || "—"}
            </dd>
            <dt className="tracking-wider">数据导出时间</dt>
            <dd>{generatedAt ? formatTimestamp(generatedAt) : "—"}</dd>
            <dt className="tracking-wider">尝试次数</dt>
            <dd>{run.attempts.length}</dd>
            <dt className="tracking-wider">最后判定</dt>
            <dd className={run.last_attempt_passed ? "text-emerald-300" : "text-rose-300"}>
              {run.last_attempt_passed ? "通过" : "未通过"}
            </dd>
          </dl>
        </div>
        {run.fuse_reason ? (
          <p className="mt-4 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
            熔断原因：{fuseReasonLabel(run.fuse_reason)}
          </p>
        ) : null}
      </section>

      <Panel
        index="01"
        title="任务阶段与每次尝试"
        hint="看看任务走到哪一步，以及每次尝试跑了哪些检查、花了多久、为什么没过。点击上方标签可以切换查看。"
      >
        <div className="space-y-4">
          <StateTimeline finalState={run.final_state} />
          <AttemptTimeline key={run.task_id} attempts={run.attempts} />
        </div>
      </Panel>

      <Panel
        index="02"
        title="改动范围核对"
        hint="左边是任务允许修改的文件，右边是实际改动的文件。多出来的文件会标红，表示越界。"
      >
        <ScopePanel run={run} />
      </Panel>

      <Panel
        index="03"
        title="交接材料"
        hint="任务通过时给你一份终审材料；中途熔断时给你一份故障现场材料。都可以一键复制或下载。"
      >
        <PackPanel run={run} />
      </Panel>
    </div>
  );
}
