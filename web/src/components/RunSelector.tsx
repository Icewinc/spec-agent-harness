import { stateBadgeTone, stateLabel } from "../lib";
import type { Run } from "../types";
import { Badge } from "./Badges";

export function RunSelector({
  runs,
  selectedTaskId,
  onSelect,
}: {
  runs: Run[];
  selectedTaskId: string;
  onSelect: (taskId: string) => void;
}) {
  return (
    <div className="flex gap-3 overflow-x-auto pb-1">
      {runs.map((run) => {
        const active = run.task_id === selectedTaskId;
        return (
          <button
            key={run.task_id}
            type="button"
            onClick={() => onSelect(run.task_id)}
            className={`min-w-64 max-w-sm shrink-0 rounded-xl border p-3 text-left transition-colors ${
              active
                ? "border-sky-400/50 bg-sky-500/10"
                : "border-white/10 bg-white/[0.02] hover:bg-white/[0.05]"
            }`}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[11px] text-slate-400">
                {run.task_id}
              </span>
              <Badge tone={stateBadgeTone(run.final_state)}>
                {stateLabel(run.final_state)}
              </Badge>
            </div>
            <p className="mt-1.5 text-sm font-medium leading-snug text-slate-200">
              {run.scenario_title}
            </p>
            <p className="mt-1 text-[11px] text-slate-500">
              {run.attempts.length} 次尝试 · 任务等级 {run.tier}
            </p>
          </button>
        );
      })}
    </div>
  );
}
