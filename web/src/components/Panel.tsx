import type { ReactNode } from "react";

export function Panel({
  index,
  title,
  hint,
  children,
}: {
  index: string;
  title: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <section className="rounded-2xl border border-white/10 bg-white/[0.025] p-5 shadow-xl shadow-black/20">
      <header className="mb-5 flex items-start gap-3">
        <span className="mt-0.5 font-mono text-xs font-semibold text-sky-400">
          {index}
        </span>
        <div>
          <h2 className="text-sm font-semibold tracking-wide text-slate-100">
            {title}
          </h2>
          {hint ? (
            <p className="mt-0.5 text-xs leading-relaxed text-slate-400">{hint}</p>
          ) : null}
        </div>
      </header>
      {children}
    </section>
  );
}
