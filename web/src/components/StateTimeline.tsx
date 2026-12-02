import { Fragment } from "react";

import type { NodeStatus } from "../lib";
import { stateTimeline } from "../lib";

const STATUS_STYLES: Record<NodeStatus, string> = {
  done: "border-emerald-500/40 bg-emerald-500/10 text-emerald-200",
  active:
    "border-sky-400/60 bg-sky-500/20 text-sky-100 shadow-[0_0_24px_rgba(56,189,248,0.18)]",
  pending: "border-white/10 bg-white/[0.02] text-slate-500",
  failed:
    "border-rose-500/60 bg-rose-500/20 text-rose-100 shadow-[0_0_24px_rgba(244,63,94,0.25)]",
};

const DOT_STYLES: Record<NodeStatus, string> = {
  done: "bg-emerald-400",
  active: "bg-sky-400 animate-pulse",
  pending: "bg-slate-600",
  failed: "bg-rose-400",
};

export function StateTimeline({ finalState }: { finalState: string }) {
  const nodes = stateTimeline(finalState);

  return (
    <div className="overflow-x-auto pb-1">
      <div className="flex min-w-max items-center gap-2">
        {nodes.map((node, index) => (
          <Fragment key={node.key}>
            {index > 0 ? (
              <span className="text-slate-600" aria-hidden="true">
                →
              </span>
            ) : null}
            <div
              className={`flex items-center gap-2 rounded-xl border px-3 py-2 ${STATUS_STYLES[node.status]}`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${DOT_STYLES[node.status]}`}
                aria-hidden="true"
              />
              <span className="text-xs font-semibold tracking-wider">
                {node.label}
              </span>
            </div>
          </Fragment>
        ))}
      </div>
    </div>
  );
}
