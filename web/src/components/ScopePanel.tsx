import {
  allChangedFiles,
  extractDiff,
  outOfScopeFiles,
  scopeViolations,
} from "../lib";
import type { Run } from "../types";
import { Badge } from "./Badges";

function FileList({
  files,
  emptyLabel,
  violations,
}: {
  files: string[];
  emptyLabel: string;
  violations?: Set<string>;
}) {
  if (files.length === 0) {
    return <p className="text-xs text-slate-500">{emptyLabel}</p>;
  }
  return (
    <ul className="space-y-1.5">
      {files.map((file) => {
        const violated = violations?.has(file) ?? false;
        return (
          <li
            key={file}
            className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-1.5 font-mono text-xs ${
              violated
                ? "border-rose-500/40 bg-rose-500/10 text-rose-200"
                : "border-white/10 bg-white/[0.02] text-slate-300"
            }`}
          >
            <span className="break-all">{file}</span>
            {violated ? (
              <Badge tone="danger">HARD_RED_LINE</Badge>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

export function ScopePanel({ run }: { run: Run }) {
  const changed = allChangedFiles(run);
  const violations = new Set([...outOfScopeFiles(run), ...scopeViolations(run)]);
  const diff = extractDiff(run.review_pack_md ?? run.escalation_packet_md);

  return (
    <div className="space-y-4">
      <div className="grid gap-4 md:grid-cols-2">
        <div>
          <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            允许修改 · allowed_files
          </p>
          <FileList files={run.allowed_files} emptyLabel="（未记录白名单）" />
        </div>
        <div>
          <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            实际改动 · changed_files
          </p>
          <FileList
            files={changed}
            emptyLabel="（尚无改动）"
            violations={violations}
          />
        </div>
      </div>

      {run.forbidden_actions.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[11px] uppercase tracking-wider text-slate-400">
            硬红线声明
          </span>
          {run.forbidden_actions.map((action) => (
            <Badge key={action} tone="warn">
              {action}
            </Badge>
          ))}
        </div>
      ) : null}

      {run.spec_raw ? (
        <details className="rounded-xl border border-white/10 bg-black/20">
          <summary className="cursor-pointer px-4 py-2.5 text-xs text-slate-300 hover:text-white">
            展开冻结的 TASK-SPEC
          </summary>
          <pre className="max-h-80 overflow-auto border-t border-white/10 p-4 font-mono text-[11px] leading-relaxed text-slate-300">
            {run.spec_raw}
          </pre>
        </details>
      ) : null}

      {diff ? (
        <details className="rounded-xl border border-white/10 bg-black/20">
          <summary className="cursor-pointer px-4 py-2.5 text-xs text-slate-300 hover:text-white">
            展开完整 git diff
          </summary>
          <pre className="max-h-96 overflow-auto border-t border-white/10 p-4 font-mono text-[11px] leading-relaxed text-slate-300">
            {diff}
          </pre>
        </details>
      ) : null}
    </div>
  );
}
