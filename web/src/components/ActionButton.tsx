import { useState } from "react";

const TONES = {
  default: "border-white/15 bg-white/5 text-slate-200 hover:bg-white/10",
  primary: "border-sky-400/40 bg-sky-500/15 text-sky-200 hover:bg-sky-500/25",
  danger: "border-rose-400/40 bg-rose-500/15 text-rose-200 hover:bg-rose-500/25",
} as const;

export type ActionTone = keyof typeof TONES;

export function ActionButton({
  label,
  doneLabel = "已复制",
  tone = "default",
  onRun,
}: {
  label: string;
  doneLabel?: string;
  tone?: ActionTone;
  onRun: () => void | Promise<void>;
}) {
  const [state, setState] = useState<"idle" | "done" | "error">("idle");

  async function handleClick() {
    try {
      await onRun();
      setState("done");
    } catch {
      setState("error");
    }
    window.setTimeout(() => setState("idle"), 1800);
  }

  return (
    <button
      type="button"
      onClick={handleClick}
      className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${TONES[tone]}`}
    >
      {state === "done" ? doneLabel : state === "error" ? "操作失败" : label}
    </button>
  );
}
